from __future__ import annotations
import json
import sys
import threading
import time
import urllib.parse
import zlib
import model_server as MS
import tap_points as T

class RemotePlayRunner:
    clashai_inputs = False
    has_extras = False
    deal_rule = False
    uses_firstlight_observation = False
    api_deck_state = 'n/a'
    opponent_source = 'not tracked'
    elixir_lead = 0
    update = 'served'
    sample = True

    def __init__(self, model: str, info: dict | None=None):
        self.model_name = model
        self.name = model.removeprefix('policy:').removesuffix(MS.REMOTE)
        if info is None:
            body, _ = MS._request(f'/info?model={urllib.parse.quote(self.name)}', timeout=10)
            info = json.loads(body)
        self.target_delay = int(info.get('target_delay', 22))
        self.first_decision_tick = int(info.get('first_decision_tick', 0))
        self.decision_ticks = int(info.get('decision_ticks', 5))
        self.messages: list[str] = []
        self.opponent_seen: set[int] = set()
        self.unknown_cards: list[int] = []
        self.fast_reaction = True
        self.side = 0
        self.frame, self.plays, self.queue = (None, [], [])
        self.last_ms = self.last_error = None
        self.round_trips: list[float] = []
        self.busy: dict = {}
        self.last_error_at = 0.0
        self.no_player = {'text': '', 'at': 0.0, 'count': 0, 'told': False}
        self.failing_since = None
        self.agent = self

    @property
    def owner(self) -> int:
        viewer = sys.modules.get('viewer')
        health = (getattr(viewer, 'STATE', None) or {}).get('health') or {}
        return health['local_side'] if health.get('local_side') in (0, 1) else self.side

    def _post(self, request: dict, timeout: float) -> dict:
        headers = {'Content-Type': 'application/octet-stream'}
        account = MS.RemoteAgent.account(self)
        if account:
            headers['X-Account'] = account
        if MS.HELLO.console:
            headers['X-Console'] = MS.HELLO.console
        if request.get('op') == 'decide' and self.last_ms is not None:
            headers['X-Last-Ms'] = f'{self.last_ms:.0f}'
        if request.get('op') == 'decide' and (not account) and (time.time() - self.no_player['at'] < 3.0):
            raise RuntimeError(self.no_player['text'])
        if account:
            self.no_player.update(count=0, told=False)
        if request.get('op') == 'decide' and time.time() < self.busy.get('until', 0.0):
            raise RuntimeError(self.busy['text'])
        started = time.perf_counter()
        try:
            body, _ = MS._request(f'/play?model={urllib.parse.quote(self.name)}', zlib.compress(json.dumps(request, separators=(',', ':')).encode(), 1), headers, timeout=timeout, start=request.get('op') == 'start')
        except RuntimeError as error:
            text = str(error)
            number = MS.error_code(text)
            code = MS.KINDS.get(number, '')
            now = time.time()
            if number:
                self.failing_since = None
            else:
                self.failing_since = self.failing_since or now
            if not number and now - self.failing_since < MS.RemoteAgent.HICCUP:
                self.last_ms = max(self.last_ms or 0.0, timeout * 1000)
                raise
            self.last_error, self.last_error_at = (MS.shown(number) if number else 'Error 131', now)
            if request.get('op') == 'decide':
                self.run199 = getattr(self, 'run199', 0) + 1 if number == '199' else 0
            if number == '119':
                self.busy['count'] = self.busy.get('count', 0) + 1
                self.busy.update(text=text, until=now + min(2.0, 0.5 * 2 ** min(self.busy['count'] - 1, 2)))
            elif number == '115':
                self.busy.update(text=text, until=now + 3.0)
                if now - self.busy.get('hello_at', 0.0) > 20.0:
                    self.busy['hello_at'] = now
                    threading.Thread(target=MS.HELLO.check_now, daemon=True).start()
            if number == '107' and (not account):
                self.no_player.update(text=text, at=time.time(), count=self.no_player['count'] + 1)
                if self.no_player['count'] >= 3 and (not self.no_player['told']):
                    self.no_player['told'] = True
                    threading.Thread(target=self._tell_no_player, daemon=True).start()
            if number == '111' and request.get('op') == 'start' and self._other_model():
                return self._post(request, timeout)
            if code in ('bind', 'wait'):
                MS.HELLO.subscription = {**MS.HELLO.subscription, 'needs_binding': code == 'bind'}
            elif MS.refused(text) and MS.HELLO.on_command is not None:
                MS.HELLO.refusal, MS.HELLO.refusal_code, MS.HELLO.refusal_number = (MS.shown(number), code, number)
                MS.HELLO.ok_at = 0.0
                MS.HELLO.on_command({'op': 'refused', 'text': MS.shown(number)})
            raise
        self.last_error, self.failing_since = (None, None)
        self.run199 = 0
        self.busy.clear()
        self.last_ms = (time.perf_counter() - started) * 1000
        if request.get('op') == 'decide':
            self.round_trips = (self.round_trips + [self.last_ms])[-40:]
        elif request.get('op') == 'start':
            self.round_trips = []
        reply = json.loads(body)
        if reply.get('commands'):
            threading.Thread(target=MS.HELLO.handle, args=(reply['commands'],), daemon=True).start()
        return reply

    def _other_model(self) -> bool:
        if getattr(self, '_moved_at', 0.0) and time.time() - self._moved_at < 5.0:
            return False
        try:
            body, _ = MS._request('/models', timeout=3)
            names = [str(n) for n in json.loads(body)]
        except Exception:
            return False
        if not names or self.name in names:
            return False
        old, self.name = (self.name, names[0])
        self.model_name = self.model_name[:len(self.model_name) - len(old + MS.REMOTE)] + self.name + MS.REMOTE
        self._moved_at = time.time()
        self.messages.append(f'{old} is no longer on this key: playing with {self.name}')
        return True

    def _tell_no_player(self) -> None:
        try:
            viewer = sys.modules.get('viewer')
            state = getattr(viewer, 'STATE', None) or {}
            accounts, health, frame = (state.get('accounts'), state.get('health') or {}, state.get('frame') or {})
            rows = [(a.get('side'), a.get('lo') is not None) for a in accounts or [] if a]
            age = time.time() - state['queue_updated'] if state.get('queue_updated') else None
            text = f"the reader gives no player for this side, so the server answers 107 to every decision\nplayer rows (side, id read): {(rows if accounts is not None else 'none yet')}\nlocal side {health.get('local_side')}, side sent {self.owner}, game mode {frame.get('game_mode')}, battle active {frame.get('battle_active')}, tick {frame.get('tick')}\nplay queue last read {('never' if age is None else f'{age:.0f} s ago')}; reader error: {str(state.get('error') or '-')[:200]}"
            MS._request('/report', json.dumps({'where': 'console: no player read in a battle (107)', 'error': text, 'version': MS.installed_version()}).encode(), {'Content-Type': 'application/json'}, timeout=10)
        except Exception:
            self.no_player.update(told=False, count=0)

    def set_action_temperature(self, temperature) -> None:
        pass

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **_):
        self.side = int(actor_owner)
        self.opponent_seen = set()
        self.no_player.update(text='', at=0.0, count=0, told=False)
        MS.SERVERS.new_battle()
        MS.HELLO.check_now()
        self._end_first()
        self.playing_as = ''
        self.own_deck, self.game_mode = ([], None)
        self.battle_id = self._battle_now()
        reply = self._post({'op': 'start', 'side': self.side, **self._named()}, timeout=10)
        self._playing(reply)
        if MS.SERVERS.hopped:
            MS.HELLO.check_now()

    def _playing(self, reply) -> None:
        said = reply.get('playing') if isinstance(reply, dict) else None
        if isinstance(said, str):
            self.playing_as = ''.join((c for c in said if c.isalnum() or c in ' +-().'))[:60].strip()

    @staticmethod
    def _battle_now() -> str:
        viewer = sys.modules.get('viewer')
        frame = (getattr(viewer, 'STATE', None) or {}).get('frame') or {}
        return str((frame.get('chain') or {}).get('battle') or '')[:40]

    def _named(self) -> dict:
        named = getattr(self, 'battle_id', '')
        return {'battle': named} if named else {}

    def end_battle(self) -> None:
        MS.SERVERS.end_battle()
        result, self.last_result = (getattr(self, 'last_result', None), None)
        request = {'op': 'end', 'side': self.side, **self._named(), **({'result': result} if result else {}), **self._played_with()}
        self._ending = threading.Thread(target=lambda: self._quiet(request), daemon=True)
        self._ending.start()

    def _played_with(self) -> dict:
        deck, mode = (getattr(self, 'own_deck', None) or [], getattr(self, 'game_mode', None))
        return {**({'deck': deck} if deck else {}), **({'mode': mode} if isinstance(mode, int) else {})}
    END_FIRST_S = 1.0

    def _end_first(self) -> None:
        ending, self._ending = (getattr(self, '_ending', None), None)
        if ending is not None and ending.is_alive():
            ending.join(timeout=self.END_FIRST_S)

    def _quiet(self, request: dict) -> None:
        try:
            self._post(request, timeout=5)
        except Exception:
            pass

    def warm_up(self) -> float:
        return 0.0

    def report_unknown(self, final=False) -> None:
        pass

    def check_line(self, plays: int) -> str:
        return f'{self.model_name}: plays this battle: {plays}'

    def turn_tick(self, tick: int) -> int:
        return int(tick) - int(tick) % self.decision_ticks

    def observe(self, observation) -> None:
        pass

    def register_plays(self, plays, revealed=None):
        for p in plays:
            if p.get('kind', 'card') == 'card' and int(p.get('side', -1)) == 1 - self.side:
                self.opponent_seen.add(int(p['card_id']))
        return []

    def adopt_api_deck(self, cards) -> str:
        return ''

    def attribute_opponent_abilities(self, plays, opponent_player) -> list[str]:
        return []

    def tracked_decks(self):
        return None

    def hand_forms(self, *args, **kwargs):
        return None

    def see(self, frame: dict, plays: list[dict], queue: list[dict] | None=None) -> None:
        self.frame, self.plays, self.queue = (frame, plays, queue or [])

    def decide(self, observation):
        frame = self.frame
        reply = self._post({'op': 'decide', 'side': self.side, **self._named(), 'frame': frame, 'plays': self.plays, 'queue': self.queue, 'fast_reaction': bool(self.fast_reaction)}, timeout=MS.RemoteAgent.timeout)
        self._playing(reply)
        ours = next((p for p in frame.get('players') or () if p.get('side') == self.side), {})
        deck, hand = (ours.get('deck_card_ids') or [], ours.get('hand_deck_indices') or [])
        if len(deck) == 8:
            self.own_deck, self.game_mode = (sorted((int(c) for c in deck)), frame.get('game_mode'))
        controllers = sorted({int(a.get('controller_slot', 0)) for a in ours.get('abilities') or () if int(a.get('controller_slot', 0)) > 0})
        moves = []
        for points in reply.get('taps') or []:
            read = T.read_taps(points, self.side, controllers)
            if read and read[0] == 'card':
                _, slot, column, row = read
                if slot < len(hand) and 0 <= hand[slot] < len(deck):
                    moves.append(('play_card', slot, int(deck[hand[slot]]), [column, row], 0))
            elif read and read[0] == 'ability':
                moves.append(('press_ability', int(read[1]), None, None, 0))
        return moves
