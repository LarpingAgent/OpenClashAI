from __future__ import annotations
import os
import pickle
import struct
import subprocess
import sys
import threading
from pathlib import Path
HERE = Path(__file__).resolve().parent
CLASHAI = HERE.parent
NAME = 'fl:everlight'
ROOT = Path(os.environ.get('EVERLIGHT_ROOT') or CLASHAI / 'ref-firstlight-yesdelay')
CHECKPOINT = ROOT / 'checkpoints/Everlight/v15-general-il100-kl5e-2-v80.pt'
SHA256 = '39e3a6e9929227aea0ad9841c5aa050ac10fa0061b8aa969708331a0f73adf12'
COMMAND_AGE_TICKS = 21
TRAINED_DELAY_TICKS = 20
NOTES = ['Plays land later than it was trained for. In its training a card takes effect 20 ticks (1.0 s) after the touch, touched 0-4 ticks after the decision. Live, the game executes a command 21 ticks after its issue tick, the issue tick comes 1-6 ticks after our tap, and the tap follows the decision by the frame age and the inference time. So each play lands about 3-8 ticks (0.15-0.4 s) later than it expects. The console taps at once and logs every play\'s lateness ("late play").', 'Its ticks-left input for its own card on the way is not fed. The checkpoint zeroes that input itself (neutralize_pending_ticks_remaining), so nothing is lost. The in-flight flag, the target tile and the ability flag are fed.', 'A play the console holds (elixir not credited yet, or the card just dealt) counts as on its way from the decision, as in its training. If the console drops it after 1.5 s, the model had counted on a play that never happened. Each drop is logged.', 'The same gaps as the other FirstLight models: no combat event stream (damage, shields, effects), spell objects not on the board, the plain Tower Princess assumed. Cards newer than its 15.535 catalog are refused and logged per battle.', 'Opponent cards are given to it only once they have landed. A card the game lists as revealed earlier is held back until a play of it has executed.']

def available() -> list[str]:
    return [NAME] if CHECKPOINT.is_file() else []

def is_everlight(model) -> bool:
    return str(model) == NAME

class _Move(tuple):
    source_entity = None
    ability_id = None
    delay_bin = None

class EverlightRunner:
    uses_firstlight_observation = True
    clashai_inputs = False
    has_extras = False
    deal_rule = False
    elixir_lead = 0
    timing = 'live'
    target_delay = TRAINED_DELAY_TICKS
    timing_note = ' -- tapped at once: it was trained with a play taking effect 20 ticks after its touch, and live the game needs 21 after the issue tick, so every play lands later than it expects (each counted: "late play")'

    def __init__(self, model: str=NAME, device: str='cpu', sample: bool=True):
        if not CHECKPOINT.is_file():
            raise FileNotFoundError(f'{CHECKPOINT} not found (FirstLight_CR yes-delay checkout: git -C ref-firstlight worktree add ../ref-firstlight-yesdelay origin/yes-delay)')
        self.model_name = model
        self._lock = threading.Lock()
        log = open(CLASHAI / 'build' / f"everlight_{os.environ.get('CR_CONSOLE_PORT', '8777')}.log", 'ab')
        env = {**os.environ, 'FIRSTLIGHT_ROOT': str(ROOT), 'PYTHONUNBUFFERED': '1'}
        self.proc = subprocess.Popen([sys.executable, str(HERE / 'everlight_worker.py'), str(CHECKPOINT)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=log, env=env, cwd=str(CLASHAI))
        log.close()
        first = self._read()
        if 'error' in first:
            self.close()
            raise RuntimeError(first['error'])
        self.info = first['ok']
        self._mirror(first.get('state') or {})
        self.decision_ticks = int(self.info['decision_ticks'])
        self.first_decision_tick = int(self.info['first_decision_tick'])
        self.trained_action_temperature = float(self.info['action_temperature'])
        self.update = self.info.get('update')
        self.sample = bool(sample)
        self.session = None
        self.actor_owner = None
        self.opponent_seen: list[int] = []
        self.opponent_source = 'unknown'
        self.api_deck_state = 'none'
        self.messages: list[str] = []
        self.refused: list = []
        self._executed_opponent: set[int] = set()

    def _read(self) -> dict:
        head = self.proc.stdout.read(4)
        if len(head) < 4:
            raise RuntimeError(f'Everlight process ended (exit {self.proc.poll()}); see build/everlight_*.log')
        size, = struct.unpack('<I', head)
        return pickle.loads(self.proc.stdout.read(size))

    def _call(self, method: str, *args, **kwargs):
        with self._lock:
            data = pickle.dumps((method, args, kwargs), protocol=pickle.HIGHEST_PROTOCOL)
            self.proc.stdin.write(struct.pack('<I', len(data)) + data)
            self.proc.stdin.flush()
            reply = self._read()
        self._mirror(reply.get('state') or {})
        if 'error' in reply:
            raise RuntimeError(reply['error'])
        return reply['ok']

    def _mirror(self, state: dict) -> None:
        for name in ('opponent_seen', 'opponent_source', 'api_deck_state'):
            if name in state:
                setattr(self, name, state[name])
        self.messages = getattr(self, 'messages', []) + list(state.get('messages') or ())

    def close(self) -> None:
        proc = getattr(self, 'proc', None)
        if proc is not None and proc.poll() is None:
            try:
                proc.stdin.close()
                proc.wait(timeout=5)
            except Exception:
                proc.kill()

    def __del__(self):
        self.close()

    def load_notes(self) -> list[str]:
        i = self.info
        return [f"Everlight: {i['checkpoint_id']} (PPO update {i['update']}, sha256 {str(i['sha256'])[:12]}...{(' matches the manifest' if i['sha256'] == SHA256 else ' DOES NOT MATCH the manifest')}), loaded in {i['load_s']:.1f} s on FirstLight yes-delay ({i['firstlight_root']}); {i['card_runtime_features']} card runtime features, delay policy {i['delay_policy']}, touch bins {list(i['delay_offset_ms'])} ms, gate temperature {i['gate_temperature']:g}"] + [f'Everlight input gap: {note}' for note in NOTES]

    def set_action_temperature(self, temperature) -> None:
        self._call('set_action_temperature', temperature)

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation, initial_elixir, our_forms=None, opponent_forms=None) -> None:
        self._call('set_sample', self.sample)
        self._call('start_battle', list(our_deck), None if opponent_deck is None else list(opponent_deck), int(actor_owner), observation.to_dict(), {int(k): float(v) for k, v in initial_elixir.items()}, our_forms=None if our_forms is None else list(our_forms), opponent_forms=None if opponent_forms is None else list(opponent_forms))
        self.session = True
        self.actor_owner = int(actor_owner)
        self._executed_opponent = set()

    def end_battle(self) -> None:
        if self.session is not None:
            self._call('end_battle')
        self.session = None

    def adopt_api_deck(self, cards) -> str:
        return self._call('adopt_api_deck', [int(c) for c in cards or ()])

    def register_plays(self, plays, revealed=None):
        if self.session is None:
            return []
        opponent = 1 - self.actor_owner
        for play in plays or ():
            if play.get('kind', 'card') == 'card' and int(play.get('side', -1)) == opponent:
                self._executed_opponent.add(int(play['card_id']))
        landed = {int(k): [c for c in v if int(k) != opponent or int(c) in self._executed_opponent] for k, v in (revealed or {}).items()}
        refused = [tuple(r) for r in self._call('register_plays', _plain_plays(plays), landed)]
        self.refused.extend(refused)
        return refused

    def attribute_opponent_abilities(self, plays, opponent_player) -> list[str]:
        if self.session is None:
            return []
        result = self._call('attribute_opponent_abilities', _plain_plays(plays), opponent_player)
        joined = {tuple(key): (card, cost) for key, card, cost in result['joined']}
        for play in plays or ():
            key = (play.get('side'), play.get('issue_tick'), play.get('seq'))
            if key in joined and play.get('ability_card') is None:
                play['ability_card'], play['ability_cost'] = joined[key]
        return list(result['notes'])

    def tracked_decks(self) -> dict[int, tuple[int, ...]]:
        if self.session is None:
            return {}
        return {int(k): tuple(v) for k, v in self._call('tracked_decks').items()}

    def hand_forms(self, deck, form_flags, evo_progress=None, evo_required: dict | None=None) -> dict[int, int]:
        return {int(k): int(v) for k, v in self._call('hand_forms', list(deck or ()), list(form_flags or ()), None if evo_progress is None else list(evo_progress), None if evo_required is None else dict(evo_required)).items()}

    def observation_options(self, me: dict, in_flight, deferred, abilities_in_flight, tick: int) -> dict:
        deck = list(me.get('deck_card_ids') or ())
        hand = list(me.get('hand_deck_indices') or ())

        def position_of(deck_index):
            return hand.index(deck_index) if deck_index in hand else None
        pending, reserved_add = ([], 0.0)
        for flight in in_flight:
            issue = flight.get('issue_tick')
            expected = (issue if issue is not None else flight['tap_tick'] + 2) + COMMAND_AGE_TICKS
            pending.append({'kind': 'card', 'card_id': flight['card'], 'hand_slot': position_of(flight.get('slot')), 'grid': (flight['column'], flight['row']), 'requested_tick': flight.get('turn') or flight['tap_tick'], 'expected_tick': expected, 'id': f"tap-{flight['tap_tick']}-{flight['card']}"})
        for move in deferred:
            card = int(move['card'])
            index = deck.index(card) if card in deck else None
            pending.append({'kind': 'card', 'card_id': card, 'hand_slot': position_of(index), 'grid': (move['column'], move['row']), 'requested_tick': move.get('turn', tick), 'expected_tick': int(tick) + 2 + COMMAND_AGE_TICKS, 'id': f"held-{move.get('turn')}-{card}"})
            if not move.get('deal_wait'):
                from firstlight_obs import CARDS
                reserved_add += float(CARDS.get(card, {}).get('elixir') or 0)
        for ability in abilities_in_flight:
            pending.append({'kind': 'ability', 'source_entity': ability.get('source'), 'requested_tick': tick, 'expected_tick': int(tick) + COMMAND_AGE_TICKS, 'id': f"ability-{ability.get('slot')}"})
        return {'pending': pending, 'touch_window': True, 'reserved_add': reserved_add}

    def warm_up(self) -> float:
        import time
        started = time.time()
        self._call('warm_up')
        return (time.time() - started) * 1000.0

    def turn_tick(self, tick: int) -> int:
        return int(tick) - int(tick) % self.decision_ticks

    def observe(self, observation) -> None:
        if self.session is not None:
            self._call('observe', observation.to_dict())

    def decide(self, observation):
        if self.session is None:
            return []
        result = self._call('decide', observation.to_dict())
        moves = []
        for m in result['moves']:
            move = _Move((m['kind'], m['hand_slot'], m['card_id'], m['target_grid'], m['offset']))
            move.source_entity, move.ability_id, move.delay_bin = (m['source_entity'], m['ability_id'], m['delay_bin'])
            moves.append(move)
        self.last_decide_ms = float(result['ms'])
        return moves

def _plain_plays(plays) -> list[dict]:
    return [{k: v for k, v in play.items() if isinstance(v, (int, float, str, bool, type(None), tuple, list))} for play in plays or ()]
