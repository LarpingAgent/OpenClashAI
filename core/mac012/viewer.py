from __future__ import annotations
import json
import os
import sys
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from mac_profile import ADB, CLASHAI, READER, SERIAL, apply
import device_tools as DT
import two_v_two as TV
apply()
from native_core.mumu_live_protocol import BattleClockGuard, install_reader, root_command, start_reader, verify_runtime
PORT = 8777
CATALOG = CLASHAI / 'live_card_catalog.json'
STATE: dict = {'frame': None, 'health': None, 'error': None, 'updated': 0.0, 'queue': [], 'gap': None, 'queue_updated': 0.0, 'accounts': None, 'revealed': None, 'plays': [], 'plays_battle': None, 'two_v_two': None, 'plays_raw': []}
DECKS = CLASHAI / 'build' / 'decks'
LOCK = threading.Lock()
SESSION = CLASHAI / 'artifacts' / 'viewer-sessions' / time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())
QUIET = (CLASHAI / 'play-only').exists()

class _Nothing:

    def write(self, *_):
        pass

    def flush(self):
        pass

    def roll(self):
        pass

    def close(self):
        pass
READER_MS = int(os.environ.get('CR_READER_MS', '50'))
QUEUE_MS = int(os.environ.get('CR_QUEUE_MS', '50'))

def mine(entry: dict) -> bool:
    return entry.get('account_lo', -1) >= 0

def catalog() -> dict[int, dict]:
    if not CATALOG.is_file():
        return {}
    data = json.loads(CATALOG.read_text())
    return {row['card_id']: {'name': row['display_name'], 'elixir': row['elixir'], 'type': row['type'], 'evolution_cycles': row.get('evolution_cycles'), 'evolution_plays': row.get('evolution_plays'), 'rarity': row.get('rarity'), 'has_evo': bool(row.get('evolution_form')), 'has_hero': bool(row.get('hero_form'))} for row in data.get('cards', [])}
HERO_FORMS_NOT_IN_CATALOG = (26000023,)
CARDS = catalog()
for _card in HERO_FORMS_NOT_IN_CATALOG:
    if _card in CARDS:
        CARDS[_card]['has_hero'] = True
ABILITY_COMMAND_ID = 65535

def _forms() -> dict[int, tuple[int, int]]:
    if not CATALOG.is_file():
        return {}
    table = {}
    for row in json.loads(CATALOG.read_text()).get('cards', []):
        if row.get('evolution_form_id'):
            table[int(row['evolution_form_id'])] = (int(row['card_id']), 1)
        if row.get('hero_form_id'):
            table[int(row['hero_form_id'])] = (int(row['card_id']), 2)
    return table
FORMS = _forms()

def real_form(card_id: int, flagged: int) -> int:
    card = CARDS.get(int(card_id), {})
    if flagged == 1 and (not card.get('has_evo')) and card.get('has_hero'):
        return 2
    if flagged == 2 and (not card.get('has_hero')) and card.get('has_evo'):
        return 1
    if flagged == 1 and (not card.get('has_evo')):
        return 0
    if flagged == 2 and (not card.get('has_hero')):
        return 0
    return flagged

def card_identity(raw_id: int) -> tuple[int, int, str]:
    raw_id = int(raw_id)
    if raw_id in CARDS:
        return (raw_id, 0, 'card')
    if raw_id in FORMS:
        base, form = FORMS[raw_id]
        return (base, form, 'card')
    if raw_id == ABILITY_COMMAND_ID:
        return (raw_id, 0, 'ability')
    return (raw_id, 0, 'unknown')

def to_state(frame: dict, health: dict) -> dict:
    players = []
    local_side = health.get('local_side')
    for player in frame.get('players', []):
        deck = player.get('deck_card_ids') or []

        def card(index):
            if not (isinstance(index, int) and 0 <= index < len(deck)):
                return None
            cid = deck[index]
            info = CARDS.get(cid, {})
            return {'card_id': cid, 'name': info.get('name', str(cid)), 'elixir': info.get('elixir'), 'type': info.get('type')}
        players.append({'side': player['side'], 'elixir': player['elixir_raw'] / 10000, 'revealed': [], 'hand': [card(i) for i in player.get('hand_deck_indices', [])], 'next': card(player.get('next_deck_index')), 'hand_indices': player.get('hand_deck_indices', [])})
    entities = []
    for entity in frame.get('entities', []):
        info = CARDS.get(entity['card_id'], {})
        effect = entity.get('kind') == 0
        tower = entity['card_id'] == -1 and (not effect)
        entities.append({'x': entity['x'], 'y': entity['y'], 'side': entity['side'], 'hp': entity['hp'], 'max_hp': entity['max_hp'], 'card_id': entity['card_id'], 'level': entity['level'], 'name': 'King' if tower and entity['kind'] == 12 else 'Tower' if tower else info.get('name', str(entity['card_id'])), 'tower': tower, 'effect': effect})
    return {'tick': frame.get('game_tick'), 'players': players, 'entities': entities, 'local_side': local_side, 'status': health.get('status'), 'coherent': frame.get('coherent'), 'read_us': frame.get('read_us'), 'entity_count': frame.get('decoded_entity_count')}

def kill_device_readers() -> None:
    if os.environ.get('CLASHAI_KEEP_READERS') == '1' or owner_holds_device():
        return
    try:
        subprocess.run([str(ADB), '-s', SERIAL, 'shell', root_command('for p in $(ps -A | grep -E "mumu-live-reader-v2|queue_probe" | grep -v grep | while read u pid rest; do echo $pid; done); do kill -9 $p; done')], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass
SUSPENDED = threading.Event()

def owner_holds_device() -> bool:
    if not (CLASHAI / 'play-only').exists():
        return False
    import other_consoles
    return other_consoles.taken(SERIAL)

def remove_device_tools() -> None:
    DT.forget()
    if owner_holds_device():
        return
    kill_device_readers()
    try:
        subprocess.run([str(ADB), '-s', SERIAL, 'shell', root_command('rm -f /data/local/tmp/mumu-live-reader-v2 /data/local/tmp/queue_probe /data/local/tmp/turn_clock /data/local/tmp/ui_dump /data/local/tmp/popup_probe')], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass

def pump() -> None:
    kill_device_readers()
    guard = BattleClockGuard()
    from session_frames import FrameLog
    log, in_battle = (_Nothing() if QUIET else FrameLog(SESSION), False)
    while True:
        if SUSPENDED.is_set():
            time.sleep(1)
            continue
        try:
            runtime = verify_runtime(ADB, SERIAL)
            try:
                subprocess.run([str(ADB), '-s', SERIAL, 'shell', root_command(f"sysctl -w fs.nr_open=4194304 fs.file-max=4194304 vm.max_map_count=2097152 >/dev/null 2>&1; toybox ulimit -P {runtime['pid']} -H -n 4194304 >/dev/null 2>&1; toybox ulimit -P {runtime['pid']} -S -n 4194304 >/dev/null 2>&1 || true")], capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                pass
            if DT.active():
                import native_core.mumu_live_protocol as P
                process = DT.popen(ADB, SERIAL, 'live_sampler_tbi', f"{runtime['pid']} {READER_MS} {hex(P.MANAGER_RVA)} {hex(P.ROOT_CONTEXT_OFFSET)} --unified 0", root=lambda c: P.root_command(c))
            else:
                install_reader(ADB, SERIAL, READER)
                process = start_reader(ADB, SERIAL, runtime['pid'], interval_ms=READER_MS, max_frames=0)
            started_reading = False
            for line in process.stdout:
                if SUSPENDED.is_set():
                    process.kill()
                    kill_device_readers()
                    break
                if '"mumu_live_frame"' not in line:
                    continue
                frame = duel_view(json.loads(line))
                raw_2v2, why_2v2 = (None, None)
                if TV.is_two_v_two(frame):
                    raw_2v2 = frame
                    frame, why_2v2 = two_v_two_view(frame)
                health = guard.observe(frame, now=frame['sample_monotonic_us'] / 1000000)
                health = two_v_two_health(frame, health, why_2v2) if raw_2v2 is not None else own_side_when_both_visible(frame, health)
                with LOCK:
                    STATE['frame'] = frame
                    STATE['health'] = health
                    STATE['error'] = None
                    STATE['updated'] = time.time()
                if frame.get('battle_active') and health.get('local_side') in (0, 1):
                    publish_deck(frame, health)
                    remember_opponent_deck(frame, health)
                if frame.get('battle_active'):
                    log.write(json.dumps({'frame': frame, 'health': health, **({'raw_2v2': raw_2v2} if raw_2v2 else {})}) + '\n')
                    log.flush()
                elif in_battle:
                    log.roll()
                in_battle = bool(frame.get('battle_active'))
                started_reading = True
            if DT.active() and (not started_reading):
                process.wait(timeout=5)
                why = (process.stderr.read() or '').strip()[-200:]
                raise RuntimeError(f"the reader could not start on the device ({why or 'no output'})")
        except Exception as error:
            message = f'{type(error).__name__}: {error}'
            try:
                running = subprocess.run([str(ADB), '-s', SERIAL, 'shell', 'pidof', 'com.supercell.clashroyale'], capture_output=True, text=True, timeout=10).stdout.strip()
                if not running and 'device' in subprocess.run([str(ADB), '-s', SERIAL, 'get-state'], capture_output=True, text=True, timeout=10).stdout:
                    message = 'Clash Royale is not running on this device - open the game'
            except Exception:
                pass
            with LOCK:
                STATE['error'] = message
            if ('采样器' in message or 'sampler' in message.lower()) and (CLASHAI / 'play-only').exists():
                kill_device_readers()
            if ':' in SERIAL:
                try:
                    subprocess.run([str(ADB), 'connect', SERIAL], capture_output=True, timeout=10, check=False)
                    import mac_profile
                    mac_profile._root_mode = None
                    mac_profile.root_mode(ADB, SERIAL)
                except Exception:
                    pass
            time.sleep(2)

def entry_side(entry: dict, accounts) -> int | None:
    sides = {a['lo']: a['side'] for a in accounts or [] if a}
    side = sides.get(entry.get('account_lo'))
    if side is None:
        real = [s for lo, s in sides.items() if lo is not None and lo > 0]
        side = 1 - real[0] if len(real) == 1 else None
    return side

def executed_plays(row: dict, entries: list, pending: dict) -> list[dict]:
    tick = row.get('tick_0x60')
    if tick is None:
        return []
    current = {(e.get('account_lo'), e.get('seq'), e.get('issue_tick'), e.get('card_id')): e for e in entries if e.get('card_id', 0) > 0}
    played = []
    for key, entry in list(pending.items()):
        if key in current:
            continue
        del pending[key]
        side = entry_side(entry, row.get('accounts'))
        raw_id = int(entry['card_id'])
        card_id, form_code, kind = card_identity(raw_id)
        if side is None:
            kind = 'unattributed'
        issue = entry.get('issue_tick')
        executed = int(issue) + 21 if isinstance(issue, int) and issue + 21 <= int(tick) else int(tick)
        played.append({'tick': executed, 'side': -1 if side is None else int(side), 'card_id': card_id, 'raw_card_id': raw_id, 'form_code': form_code, 'kind': kind, 'x': entry.get('x'), 'y': entry.get('y'), 'seq': entry.get('seq'), 'issue_tick': entry.get('issue_tick')})
    for key, entry in current.items():
        pending.setdefault(key, entry)
    return played

def remember_opponent_deck(frame: dict, health: dict) -> None:
    other = next((p for p in frame.get('players') or () if p.get('side') == 1 - health['local_side']), None)
    deck = (other or {}).get('deck_card_ids') or []
    flags = (other or {}).get('deck_form_flags') or []
    if len(deck) != 8 or len(flags) != 8:
        return
    battle = str((frame.get('chain') or {}).get('battle'))
    progress = list((other or {}).get('evo_progress') or [])
    with LOCK:
        STATE['opp_read'] = {'battle': battle, 'cards': [int(c) for c in deck], 'forms': [2 if int(f) & 2 else 1 if int(f) & 1 else 0 for f in flags], 'progress': (progress + [0] * 8)[:8], 'tick': int(frame.get('game_tick') or 0)}

def _device_index(serial) -> int | None:
    try:
        return (int(str(serial).rsplit(':', 1)[1]) - 26624) // 32
    except (ValueError, IndexError):
        return None
_SIDE_BY_BATTLE: dict = {}

def _hand_bar_cards() -> set[int]:
    import sys as _sys
    _sys.path.insert(0, str(CLASHAI / 'tools'))
    import ui_nav as UN
    try:
        import clash_agent as CA
        card_of = lambda art: CA.Agent.card_id(CA.card_display(art))
    except ImportError:
        card_of = _card_of_art
    UN.install(SERIAL)
    width, height = UN.screen_size(SERIAL)
    k = width / 579.07
    found = set()
    for node in UN.tree(SERIAL):
        name = node['instance'] or node['export']
        if not (node['visible'] and name) or node['m'][5] * k < 0.75 * height:
            continue
        card = card_of(name)
        if card:
            found.add(int(card))
    return found
_ICONS: dict = {}

def _card_of_art(art: str) -> int | None:
    import re as _re
    if not _ICONS:
        try:
            _ICONS.update(json.loads((Path(__file__).resolve().parent / 'data' / 'card_icons.json').read_text()))
        except (OSError, ValueError):
            _ICONS.update(icons={}, names={})
    if art in _ICONS['icons']:
        return _ICONS['icons'][art]
    m = _re.fullmatch('(.+?)_(hero_card|evolution_card_image|evolution_card|card_image|card)', art)
    stem = m.group(1) if m else art
    return _ICONS['names'].get(stem.replace('_', '').lower())
_SIDE_TRIED: dict = {}

def _work_out_side(battle, frame: dict) -> None:
    try:
        bar = _hand_bar_cards()
        best, best_hits, tie = (None, 0, False)
        for player in frame.get('players') or ():
            deck = [int(c) for c in player.get('deck_card_ids') or []]
            idx = list(player.get('hand_deck_indices') or []) + [player.get('next_deck_index')]
            cards = {deck[i] for i in idx if isinstance(i, int) and 0 <= i < len(deck)}
            hits = len(cards & bar)
            if hits > best_hits:
                best, best_hits, tie = (player.get('side'), hits, False)
            elif hits == best_hits and hits:
                tie = True
        _SIDE_BY_BATTLE[battle] = best if best_hits >= 3 and (not tie) else 'unknown'
    except Exception as error:
        _SIDE_BY_BATTLE[battle] = f'error: {error}'

def _tag(hi, lo) -> str:
    alphabet = '0289PYLQGRJCUV'
    value, digits = ((int(lo) & 4294967295) * 256 + (int(hi) & 255), '')
    while True:
        value, digit = divmod(value, 14)
        digits = alphabet[digit] + digits
        if value == 0:
            return '#' + digits

def _side_from_linked_players() -> int | None:
    if not QUIET:
        return None
    try:
        import model_server as MS
        linked = set((MS.HELLO.subscription or {}).get('players') or ())
    except Exception:
        return None
    ours = [a.get('side') for a in STATE.get('accounts') or [] if a and a.get('lo') and (_tag(a.get('hi') or 0, a['lo']) in linked)]
    return ours[0] if len(ours) == 1 and ours[0] in (0, 1) else None

def own_side_when_both_visible(frame: dict, health: dict) -> dict:
    if health.get('status') != 'both_hands_visible_readonly' or (health.get('clock_advances') or 0) < 2:
        return health
    linked_side = _side_from_linked_players()
    if linked_side is not None:
        return {**health, 'local_side': linked_side, 'can_control': True, 'status': 'live_candidate', 'side_from': 'the side whose player ID is linked to this key (both hands visible)'}
    battle = (frame.get('chain') or {}).get('battle')
    tried = _SIDE_TRIED.get(battle, 0.0)
    if battle not in _SIDE_BY_BATTLE or (_SIDE_BY_BATTLE[battle] not in (0, 1, None) and time.time() - tried > 2.0):
        _SIDE_BY_BATTLE[battle], _SIDE_TRIED[battle] = (None, time.time())
        threading.Thread(target=_work_out_side, args=(battle, dict(frame)), daemon=True).start()
    side = _SIDE_BY_BATTLE.get(battle)
    if side not in (0, 1):
        return {**health, 'status': 'both_hands_visible_working_out_our_side' if side is None else f'both_hands_visible_side_unknown ({side})'}
    return {**health, 'local_side': side, 'can_control': True, 'status': 'live_candidate', 'side_from': 'our hand bar on screen (both hands visible)'}
_SEAT_2V2: dict = {}

def _linked_accounts() -> set | None:
    if not QUIET:
        return None
    try:
        import model_server as MS
        return set((MS.HELLO.subscription or {}).get('players') or ())
    except Exception:
        return None

def two_v_two_seat(frame: dict, battle) -> tuple[int | None, str]:
    known = _SEAT_2V2.get(battle)
    if known:
        return known
    linked = _linked_accounts()
    if linked:
        hits = [int(p['side']) for p in frame.get('players') or () if (p.get('account') or [0, 0])[1] and _tag((p['account'] or [0, 0])[0], p['account'][1]) in linked]
        if len(hits) == 1:
            _SEAT_2V2[battle] = (hits[0], 'the seat whose player ID is linked to this key')
            return _SEAT_2V2[battle]
    seats = TV.visible_seats(frame)
    if len(seats) == 1:
        _SEAT_2V2[battle] = (seats[0], 'the only seat whose hand reads')
        return _SEAT_2V2[battle]
    if not seats:
        return (None, 'no hand reads yet')
    key = f'2v2:{battle}'
    tried = _SIDE_TRIED.get(key, 0.0)
    if key not in _SIDE_BY_BATTLE or (_SIDE_BY_BATTLE[key] not in (0, 1, 2, 3, None) and time.time() - tried > 2.0):
        _SIDE_BY_BATTLE[key], _SIDE_TRIED[key] = (None, time.time())
        threading.Thread(target=_work_out_side, args=(key, dict(frame)), daemon=True).start()
    seat = _SIDE_BY_BATTLE.get(key)
    if seat in seats:
        _SEAT_2V2[battle] = (seat, 'our hand bar on screen (seats ' + ', '.join(map(str, seats)) + ' read)')
        return _SEAT_2V2[battle]
    return (None, f'working out our seat (hands of seats {seats} read; hand bar: {seat})')
DUEL_MODES = {72000265, 72000267, 72000314, 72000316, 72000513}
DUEL: dict = {'battle': None, 'duel': False, 'game': 1, 'shift': 0, 'started': False, 'last_clock': None}

def _is_duel(frame: dict) -> bool:
    return frame.get('game_mode') in DUEL_MODES or any((int(p.get('deck_blocks') or 1) > 1 for p in frame.get('players') or ()))

def duel_view(frame: dict) -> dict:
    clock = (frame.get('clock') or [None])[0]
    battle = (frame.get('chain') or {}).get('battle')
    with LOCK:
        if battle != DUEL['battle']:
            DUEL.update(battle=battle, duel=False, game=1, shift=0, started=False, last_clock=None)
        if not DUEL['duel'] and frame.get('battle_active') and _is_duel(frame):
            DUEL['duel'] = True
        if not DUEL['duel'] or not isinstance(clock, int):
            return frame
        last = DUEL['last_clock']
        if last is not None and clock < last:
            DUEL.update(game=DUEL['game'] + 1, started=False)
        DUEL['last_clock'] = clock
        if clock > 0 and (not DUEL['started']):
            DUEL.update(started=True, shift=max(0, (int(frame['game_tick']) - clock - 1) // 10 * 10))
        game, shift, started = (DUEL['game'], DUEL['shift'], DUEL['started'])
    view = dict(frame)
    view['chain'] = dict(frame.get('chain') or {}, battle=f'{battle}#{game}')
    view['duel'] = {'game': game, 'shift': shift, 'started': started, 'raw_tick': frame.get('game_tick')}
    if not started:
        view['game_tick'] = 0
        return view
    for key in ('game_tick', 'server_tick', 'applied_replay_tick'):
        if isinstance(view.get(key), int) and view[key] >= 0:
            view[key] = view[key] - shift
    if isinstance(view.get('queue'), list):
        view['queue'] = [dict(e, issue_tick=e['issue_tick'] - shift) if isinstance(e, dict) and isinstance(e.get('issue_tick'), int) else e for e in view['queue']]
    return view

def duel_queue_row(row: dict) -> dict:
    with LOCK:
        if not DUEL['duel'] or row.get('battle') != DUEL['battle']:
            return row
        game, shift = (DUEL['game'], DUEL['shift'])
    row = dict(row, battle=f"{row.get('battle')}#{game}")
    if isinstance(row.get('tick_0x60'), int):
        row['tick_0x60'] -= shift
    queue = row.get('queue')
    if isinstance(queue, dict) and isinstance(queue.get('entries'), list):
        row['queue'] = dict(queue, entries=[dict(e, issue_tick=e['issue_tick'] - shift) if isinstance(e.get('issue_tick'), int) else e for e in queue['entries']])
    return row

def duel_shift() -> int:
    with LOCK:
        return DUEL['shift'] if DUEL['duel'] else 0

def two_v_two_view(frame: dict) -> tuple[dict, str | None]:
    battle = (frame.get('chain') or {}).get('battle')
    seat, how = two_v_two_seat(frame, battle)
    why = None
    if seat is None:
        why = how
        seat = (TV.visible_seats(frame) or [0])[0]
    try:
        view = TV.settle(frame, seat)
    except ValueError as error:
        why = str(error)
        view = TV.settle(frame, next((int(p['side']) for p in frame.get('players') or () if p.get('readable') is not False), seat))
    if why is None:
        with LOCK:
            STATE['two_v_two'] = {'battle': battle, 'seat': seat, 'how': how}
        view['two_v_two']['how'] = how
    return (view, why)

def two_v_two_health(view: dict, health: dict, why: str | None) -> dict:
    if why:
        return {**health, 'can_control': False, 'local_side': None, 'status': f'2v2: {why}'}
    two = view.get('two_v_two') or {}
    team = two.get('team')
    if health.get('status') not in ('live_candidate', 'both_hands_visible_readonly') or (health.get('clock_advances') or 0) < 2:
        return health
    if health.get('local_side') not in (None, team):
        return {**health, 'can_control': False, 'local_side': None, 'status': f"2v2: the guard reads side {health.get('local_side')}, our seat {two.get('me')} is side {team}"}
    return {**health, 'local_side': team, 'can_control': True, 'status': 'live_candidate', 'side_from': f"2v2 seat {two.get('me')}: {two.get('how')}"}

def publish_deck(frame: dict, health: dict) -> None:
    side = health.get('local_side')
    accounts = STATE.get('accounts') or []
    row = next((a for a in accounts if a and a.get('side') == side), None)
    account, account_hi = ((row or {}).get('lo'), (row or {}).get('hi'))
    me = next((p for p in frame.get('players', []) if p.get('side') == side), None)
    if account is None or not me or len(me.get('deck_card_ids') or []) != 8:
        return
    DECKS.mkdir(parents=True, exist_ok=True)
    target = DECKS / f'{account}.json'
    body = {'account_lo': account, 'account_hi': account_hi, 'deck': me['deck_card_ids'], 'forms': me.get('deck_form_flags'), 'battle': (frame.get('chain') or {}).get('battle'), 'serial': os.environ.get('CR_MUMU_SERIAL'), 'written': time.time()}
    try:
        previous = json.loads(target.read_text()) if target.is_file() else {}
    except (OSError, ValueError):
        previous = {}
    if previous.get('deck') != body['deck'] or previous.get('battle') != body['battle'] or previous.get('serial') != body['serial'] or (previous.get('account_hi') != body['account_hi']):
        if not QUIET:
            target.write_text(json.dumps(body))

def pump_queue() -> None:
    import mac_profile as _profile
    if QUIET:
        log = _Nothing()
    else:
        SESSION.mkdir(parents=True, exist_ok=True)
        log = (SESSION / 'queue.jsonl').open('a', encoding='utf-8')
    while True:
        try:
            runtime = verify_runtime(ADB, SERIAL)
            started_rva = _profile.MANAGER_RVA
            args = f"{runtime['pid']} {hex(started_rva)} {hex(_profile.ROOT_CONTEXT_OFFSET)} 0 {QUEUE_MS}"
            if DT.active():
                import native_core.mumu_live_protocol as P
                process = DT.popen(ADB, SERIAL, 'queue_probe', args, root=lambda c: P.root_command(c))
            else:
                process = subprocess.Popen([str(ADB), '-s', SERIAL, 'shell', root_command(f'/data/local/tmp/queue_probe {args}')], stdout=subprocess.PIPE, text=True, bufsize=1)
            pending: dict = {}
            failures, checked = (0, time.time())
            for line in process.stdout:
                if not line.startswith('{'):
                    continue
                row = duel_queue_row(json.loads(line))
                failures = failures + 1 if row.get('failure') else 0
                if failures and time.time() - checked > 3:
                    checked = time.time()
                    now = subprocess.run([str(ADB), '-s', SERIAL, 'shell', 'pidof', 'com.supercell.clashroyale'], capture_output=True, text=True, timeout=10).stdout.split()
                    if str(runtime['pid']) not in now or _profile.MANAGER_RVA != started_rva:
                        subprocess.run([str(ADB), '-s', SERIAL, 'shell', root_command(f"""for p in $(pgrep -f "queue_probe {runtime['pid']} "); do kill $p; done""")], capture_output=True, timeout=10)
                        process.kill()
                        with LOCK:
                            STATE['queue'] = []
                        break
                entries = row.get('queue', {}).get('entries', [])
                plays = executed_plays(row, entries, pending)
                with LOCK:
                    if STATE['plays_battle'] != row.get('battle'):
                        STATE['plays'], STATE['plays_battle'] = ([], row.get('battle'))
                        STATE['plays_raw'] = []
                    if int(row.get('player_count') or 0) == 4:
                        STATE['plays_raw'].extend(plays)
                        two = STATE.get('two_v_two') or {}
                        seat = two.get('seat') if two.get('battle') == row.get('battle') else None
                        STATE['plays'] = TV.plays_for(STATE['plays_raw'], seat) if seat is not None else []
                        STATE['accounts'] = TV.accounts_for(row.get('accounts'), seat) if seat is not None else []
                        STATE['revealed'] = TV.revealed_for(row.get('revealed'), seat) if seat is not None else None
                    else:
                        STATE['plays'].extend(plays)
                        STATE['accounts'] = row.get('accounts')
                        STATE['revealed'] = row.get('revealed')
                    STATE['queue'] = entries
                    STATE['gap'] = row.get('gap')
                    STATE['queue_updated'] = time.time()
                if entries or plays:
                    log.write(line)
                    log.flush()
        except Exception:
            time.sleep(2)

class Handler(BaseHTTPRequestHandler):

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith('/state'):
            with LOCK:
                frame, health, error = (STATE['frame'], STATE['health'], STATE['error'])
                age = time.time() - STATE['updated'] if STATE['updated'] else None
            with LOCK:
                queue, gap = (STATE['queue'], STATE['gap'])
            if frame and health and frame.get('battle_active'):
                pending = [{'x': e['x'], 'y': e['y'], 'card_id': e['card_id'], 'name': CARDS.get(e['card_id'], {}).get('name', str(e['card_id'])), 'issue_tick': e['issue_tick'], 'seq': e['seq']} for e in queue if mine(e)]
                body = {'ok': True, 'age': age, 'pending': pending, 'lag_ticks': gap, 'session': SESSION.name, **to_state(frame, health)}
            else:
                body = {'ok': False, 'age': age, 'error': error, 'status': (health or {}).get('status', 'no_battle')}
            payload = json.dumps(body).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        payload = PAGE.encode()
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.send_header('Content-Length', str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
PAGE = '<!doctype html>\n<html><head><meta charset="utf-8"><title>CR live view</title>\n<style>\n :root { --bg:#12151a; --panel:#1b1f27; --ink:#e7ecf3; --dim:#8b95a5;\n         --me:#4ea3ff; --them:#ff5f56; --line:#2a303b; }\n body { margin:0; background:var(--bg); color:var(--ink);\n        font:14px/1.45 ui-sans-serif,-apple-system,Segoe UI,Roboto,sans-serif; }\n .wrap { display:flex; gap:18px; padding:18px; align-items:flex-start; flex-wrap:wrap; }\n canvas { background:#243018; border-radius:10px; border:1px solid var(--line); }\n .panel { background:var(--panel); border:1px solid var(--line); border-radius:10px;\n          padding:14px 16px; min-width:260px; }\n h2 { font-size:13px; letter-spacing:.08em; text-transform:uppercase; color:var(--dim);\n      margin:0 0 10px; font-weight:600; }\n .row { display:flex; justify-content:space-between; gap:12px; padding:3px 0; }\n .row span:last-child { color:var(--dim); font-variant-numeric:tabular-nums; }\n .hand { display:grid; grid-template-columns:repeat(4,1fr); gap:8px; margin-top:6px; }\n .card { background:#222836; border:1px solid var(--line); border-radius:8px;\n         padding:8px 6px; text-align:center; font-size:12px; }\n .card b { display:block; font-size:12px; font-weight:600; }\n .cost { color:#c98bff; font-variant-numeric:tabular-nums; }\n .bar { height:8px; background:#2a303b; border-radius:5px; overflow:hidden; margin-top:6px; }\n .bar i { display:block; height:100%; background:linear-gradient(90deg,#b061ff,#e06bff); }\n .bad { color:#ffb454; }\n .mine { color:var(--me); } .theirs { color:var(--them); }\n</style></head><body>\n<div class="wrap">\n  <canvas id="board" width="396" height="704"></canvas>\n  <div>\n    <div class="panel" id="status"><h2>state</h2><div id="statusBody">connecting…</div></div>\n    <div class="panel" style="margin-top:14px"><h2>you</h2>\n      <div id="meElixir"></div><div class="bar"><i id="meBar" style="width:0%"></i></div>\n      <div class="hand" id="meHand"></div>\n      <div class="row" style="margin-top:8px"><span>next</span><span id="meNext">—</span></div>\n    </div>\n    <div class="panel" style="margin-top:14px"><h2>trainer</h2>\n      <div id="themElixir"></div><div class="bar"><i id="themBar" style="width:0%"></i></div>\n      <div class="row" style="margin-top:6px"><span>hand</span><span>hidden (never sent)</span></div>\n    </div>\n  </div>\n</div>\n<script>\nconst NW = 18000, NH = 32000;\nconst cv = document.getElementById(\'board\'), cx = cv.getContext(\'2d\');\n\nfunction place(e, localSide) {\n  // canonical: local player at the bottom\n  const cxn = localSide === 1 ? NW - e.x : e.x;\n  const cyn = localSide === 1 ? NH - e.y : e.y;\n  // camera keeps native x for side 1, mirrors it for side 0\n  const fx = 1 - cxn / NW;   // camera mirrors canonical x for BOTH sides (measured)\n  return { px: fx * cv.width, py: cv.height * (1 - cyn / NH) };\n}\n\nfunction drawArena() {\n  cx.fillStyle = \'#3f6b2a\'; cx.fillRect(0, 0, cv.width, cv.height);\n  cx.fillStyle = \'#39602511\';\n  for (let r = 0; r < 32; r++) for (let c = 0; c < 18; c++)\n    if ((r + c) % 2) { cx.fillStyle = \'rgba(255,255,255,.035)\';\n      cx.fillRect(c * cv.width / 18, r * cv.height / 32, cv.width / 18, cv.height / 32); }\n  const ry = cv.height / 2 - cv.height / 32, rh = cv.height / 16;\n  cx.fillStyle = \'#2f7fb5\'; cx.fillRect(0, ry, cv.width, rh);\n  cx.fillStyle = \'#8a6a3f\';\n  cx.fillRect(cv.width * .12, ry, cv.width * .1, rh);\n  cx.fillRect(cv.width * .78, ry, cv.width * .1, rh);\n}\n\nfunction draw(s) {\n  drawArena();\n  if (!s.ok) return;\n  const ls = s.local_side == null ? 1 : s.local_side;\n  for (const p of (s.pending || [])) {     // our own plays, seen before they land\n    const { px, py } = place(p, ls);\n    cx.save(); cx.setLineDash([4, 3]); cx.lineWidth = 2; cx.strokeStyle = \'#ffd166\';\n    cx.beginPath(); cx.arc(px, py, 13, 0, 7); cx.stroke(); cx.restore();\n    cx.fillStyle = \'#ffd166\'; cx.font = \'10px ui-sans-serif\'; cx.textAlign = \'center\';\n    cx.fillText(p.name + \' →\', px, py - 18);\n  }\n  for (const e of s.entities) {\n    const { px, py } = place(e, ls);\n    const mine = e.side === ls;\n    const col = mine ? \'#4ea3ff\' : \'#ff5f56\';\n    const r = e.tower ? 15 : 8;\n    cx.beginPath(); cx.arc(px, py, r, 0, 7); cx.fillStyle = col + \'cc\'; cx.fill();\n    cx.lineWidth = 2; cx.strokeStyle = \'#0006\'; cx.stroke();\n    if (e.max_hp > 0) {\n      const w = e.tower ? 40 : 22, f = Math.max(0, Math.min(1, e.hp / e.max_hp));\n      cx.fillStyle = \'#0008\'; cx.fillRect(px - w / 2, py - r - 9, w, 4);\n      cx.fillStyle = mine ? \'#6fe27a\' : \'#ff8d84\';\n      cx.fillRect(px - w / 2, py - r - 9, w * f, 4);\n    }\n    if (!e.tower) {\n      cx.fillStyle = \'#fff\'; cx.font = \'10px ui-sans-serif\';\n      cx.textAlign = \'center\'; cx.fillText(e.name, px, py + r + 11);\n    }\n  }\n}\n\nfunction card(c) {\n  if (!c) return \'<div class="card"><b>—</b></div>\';\n  return `<div class="card"><b>${c.name}</b><span class="cost">${c.elixir ?? \'?\'}</span></div>`;\n}\n\nasync function tick() {\n  let s;\n  try { s = await (await fetch(\'/state\')).json(); }\n  catch (e) { document.getElementById(\'statusBody\').innerHTML =\n    \'<span class="bad">viewer offline</span>\'; return; }\n  draw(s);\n  const body = document.getElementById(\'statusBody\');\n  if (!s.ok) {\n    body.innerHTML = `<span class="bad">${s.status || \'waiting\'}</span>` +\n      (s.error ? `<div class="row"><span>error</span><span>${s.error}</span></div>` : \'\') +\n      `<div class="row"><span>start a battle</span><span></span></div>`;\n    return;\n  }\n  body.innerHTML =\n    `<div class="row"><span>tick</span><span>${s.tick} (${(s.tick/20).toFixed(1)}s)</span></div>` +\n    `<div class="row"><span>status</span><span>${s.status}</span></div>` +\n    `<div class="row"><span>you are</span><span class="mine">side ${s.local_side}</span></div>` +\n    `<div class="row"><span>objects</span><span>${s.entity_count}</span></div>` +\n    `<div class="row"><span>read</span><span>${s.read_us} µs</span></div>` +\n    `<div class="row"><span>frame age</span><span>${(s.age*1000).toFixed(0)} ms</span></div>` +\n    `<div class="row"><span>client lag</span><span>${s.lag_ticks ?? \'—\'} ticks (${s.lag_ticks!=null?(s.lag_ticks*50):\'—\'} ms)</span></div>` +\n    `<div class="row"><span>your pending</span><span>${(s.pending||[]).map(p=>p.name).join(\', \') || \'none\'}</span></div>` +\n    `<div class="row"><span>recording</span><span>${s.session || \'\'}</span></div>`;\n  const me = s.players.find(p => p.side === s.local_side);\n  const them = s.players.find(p => p.side !== s.local_side);\n  if (me) {\n    document.getElementById(\'meElixir\').innerHTML =\n      `<div class="row"><span>elixir</span><span>${me.elixir.toFixed(2)}</span></div>`;\n    document.getElementById(\'meBar\').style.width = (me.elixir * 10) + \'%\';\n    document.getElementById(\'meHand\').innerHTML = me.hand.map(card).join(\'\');\n    document.getElementById(\'meNext\').textContent = me.next ? me.next.name : \'—\';\n  }\n  if (them) {\n    document.getElementById(\'themElixir\').innerHTML =\n      `<div class="row"><span>elixir</span><span>${them.elixir.toFixed(2)}</span></div>`;\n    document.getElementById(\'themBar\').style.width = (them.elixir * 10) + \'%\';\n  }\n}\nsetInterval(tick, 150); tick();\n</script></body></html>\n'

def main() -> int:
    threading.Thread(target=pump, daemon=True).start()
    threading.Thread(target=pump_queue, daemon=True).start()
    server = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    print(f'viewer on http://127.0.0.1:{PORT}  (read-only; ctrl-c to stop)')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0
if __name__ == '__main__':
    raise SystemExit(main())
