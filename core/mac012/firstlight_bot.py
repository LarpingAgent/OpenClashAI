from __future__ import annotations
import os
import sys
from pathlib import Path
_CLONE = Path(__file__).resolve().parents[1] / 'ref-firstlight'
FIRSTLIGHT = Path(os.environ.get('FIRSTLIGHT_ROOT') or (_CLONE if (_CLONE / 'native_runner').is_dir() else Path.home() / 'Documents/GitHub/FirstLight_CR'))
if str(FIRSTLIGHT) not in sys.path:
    sys.path.insert(0, str(FIRSTLIGHT))
HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
CHECKPOINTS = {'fl:general': FIRSTLIGHT / 'checkpoints/General/checkpoint-step-00000460.pt', 'fl:hog1': FIRSTLIGHT / 'checkpoints/2_6hog_expert/hog26-specialist1.pt', 'fl:hog2': FIRSTLIGHT / 'checkpoints/2_6hog_expert/hog26-specialist2.pt', 'fl:il': FIRSTLIGHT / 'checkpoints/IL/checkpoint-step-00029396.pt', 'fl:active-il': FIRSTLIGHT / 'checkpoints/active IL/checkpoint-step-00000030.pt', 'clashai:v2': HERE.parent / 'runs/pc/distill-v2-final.pt', 'clashai:p3': HERE.parent / 'runs/pc/modelp3.pt', 'clashai:o1': HERE.parent / 'runs/pc/modelo1.pt', 'clashai:x1': HERE.parent / 'runs/pc/x1.pt'}

def FLO_ruleset_id() -> str:
    from firstlight_obs import ruleset_id
    return ruleset_id()

def _discover() -> None:
    for path in sorted((HERE.parent / 'runs/pc').glob('*-u[0-9]*.pt')):
        CHECKPOINTS.setdefault(f'clashai:{path.stem}', path)
_discover()

def available() -> list[str]:
    _discover()
    return [name for name, path in CHECKPOINTS.items() if path.is_file()]

class Move(tuple):
    source_entity = None
    ability_id = None

class _TeacherSession:

    def __init__(self, tensorizer):
        self.tensorizer = tensorizer

    def start_episode(self, observation, *, initial_elixir) -> None:
        self.tensorizer.start_episode(observation, initial_elixir=initial_elixir)

    def end_episode(self) -> None:
        self.tensorizer.end_episode()
MODELO1_CERTAIN_FROM = 3830

class FirstLightRunner:

    def __init__(self, model: str | None, device: str='cpu', sample: bool=True):
        from native_runner.training.v4.policy_session import load_policy_v4
        from native_runner.training.v4.expert import FIRST_POLICY_DECISION_TICK, POLICY_DECISION_TICKS
        self.model_name = model
        self.device = device
        self.decision_ticks = POLICY_DECISION_TICKS
        self.first_decision_tick = FIRST_POLICY_DECISION_TICK
        self.clashai_inputs, self.has_extras, self.elixir_lead = (False, False, 0)
        self.deal_rule = False
        self.timing = 'live'
        if model is None:
            self.model = None
        else:
            root = str(HERE.parent)
            if root not in sys.path:
                sys.path.insert(0, root)
            from il.extras import cache_static_encodings, checkpoint_extra, load_policy
            path = CHECKPOINTS.get(model, Path(model))
            self.model = load_policy(path, device)
            cache_static_encodings(self.model)
            extra = {} if str(model).startswith('fl:') else checkpoint_extra(path)
            recipe = str(extra.get('recipe', ''))
            self.clashai_inputs = recipe.startswith('clashai')
            self.deal_rule = self.clashai_inputs and str(extra.get('deal', '')) == 'mask'
            self.timing = str(extra.get('timing') or '')
            if not self.timing:
                modelo1 = 'modelo1' in str(extra.get('init', '')).replace('\\', '/') or 'modelo1' in str(path)
                self.timing = 'certain' if modelo1 and int(extra.get('update') or 0) >= MODELO1_CERTAIN_FROM else 'live'
            self.has_extras = '_extras_head' in self.model.__dict__
            self.elixir_lead = 9 if self.clashai_inputs else 0
        self.sample = bool(sample)
        self.trained_action_temperature = float(self.model.ppo_action_temperature) if self.model is not None else 1.0
        self.session = None
        self.actor_owner = None
        self.opponent_source = 'unknown'
        self.api_deck: set[int] = set()
        self.api_deck_state = 'none'
        self.messages: list[str] = []
        self.opponent_seen: list[int] = []
        self.refused: list[tuple[int, int, str]] = []
        self._processed: set = set()
        self._attributed_abilities: set[int] = set()

    def set_action_temperature(self, temperature: float | None) -> None:
        if self.model is not None:
            self.model.set_ppo_action_temperature(self.trained_action_temperature if temperature is None else max(0.01, float(temperature)))

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation, initial_elixir, our_forms=None, opponent_forms=None) -> None:
        known = opponent_deck is not None and len(opponent_deck) == 8
        if not known:
            opponent_deck, opponent_forms = (our_deck, None)
        from native_runner.contracts import EpisodeConfigV1, ObservationTier
        from native_runner.training.v4.factory import build_episode_tensorizer_v4
        from native_runner.training.v4.policy_session import PolicySessionV4
        deck0, deck1 = (tuple(our_deck), tuple(opponent_deck)) if actor_owner == 0 else (tuple(opponent_deck), tuple(our_deck))
        forms0, forms1 = (our_forms, opponent_forms) if actor_owner == 0 else (opponent_forms, our_forms)
        tags = {}
        for owner, flags in ((0, forms0), (1, forms1)):
            if flags and len(flags) == 8:
                tags[f'deck{owner}_form_availability'] = tuple((int(f) for f in flags))
        episode = EpisodeConfigV1(ruleset_id=FLO_ruleset_id(), deck0=deck0, deck1=deck1, seed=1, observation_tier=ObservationTier.FAIR, decision_hz=20.0 / self.decision_ticks, **{'tags': tags} if tags else {})
        tensorizer = build_episode_tensorizer_v4(episode, actor_owner=actor_owner)
        self.session = _TeacherSession(tensorizer) if self.model is None else PolicySessionV4(self.model, tensorizer, device=self.device, sample=self.sample)
        self.session.start_episode(observation, initial_elixir=initial_elixir)
        self.actor_owner = actor_owner
        self.opponent_seen, self.refused, self._processed = ([], [], set())
        self._attributed_abilities: set[int] = set()
        self.opponent_source = 'published' if known else 'learned'
        self.api_deck, self.api_deck_state, self.messages = (set(), 'none', [])
        if not known:
            self._forget_opponent_deck()

    def _tracker(self):
        return getattr(getattr(self.session, 'tensorizer', None), 'tracker', None)

    def _forget_opponent_deck(self) -> None:
        tracker, opponent = (self._tracker(), 1 - self.actor_owner)
        tracker.decks[opponent] = ()
        tracker._card_states[opponent] = {}
        tracker.evolution_cycle_required_by_owner[opponent] = {}
        for table in (tracker.ability_cost_by_owner_card, tracker.ability_cooldown_ticks_by_owner_card, tracker.ability_max_charges_by_owner_card):
            table[opponent] = {}

    def _register(self, owner: int, card_id: int) -> str | None:
        from native_runner.training.tracking import AvailabilityIndex, PublicCardState
        from firstlight_obs import known_cards, MIRROR_CARD_ID
        from native_runner.training.v4.factory import production_semantic_bundle
        tracker = self._tracker()
        if card_id in tracker._card_states[owner]:
            return None
        if owner == self.actor_owner:
            return 'not in our own deck'
        if card_id == MIRROR_CARD_ID:
            return 'Mirror plays are not modelled yet'
        spec = production_semantic_bundle().card_specs.get(card_id)
        if spec is None or spec.elixir_cost is None or card_id not in known_cards():
            return "not in FirstLight's card catalog (newer than 15.535?)"
        if card_id not in self.opponent_seen and len(self.opponent_seen) >= 8:
            return f"a ninth distinct card (already seen: {', '.join(map(str, self.opponent_seen))})"
        tracker.decks[owner] = tuple(tracker.decks[owner]) + (card_id,)
        tracker.card_costs.setdefault(card_id, float(spec.elixir_cost))
        tracker._card_states[owner][card_id] = PublicCardState(availability=AvailabilityIndex.UNKNOWN_INITIAL, cycle_distance=0, initial_state_known=False, evolution_cycle_required=0, evolution_cycle_remaining=0, evolution_ready=False)
        return None

    def adopt_api_deck(self, cards) -> str:
        opponent = 1 - self.actor_owner
        cards = [int(c) for c in cards or ()]
        if self.session is None or self.opponent_source != 'learned' or len(set(cards)) != 8:
            return ''
        outside = [c for c in self.opponent_seen if c not in cards]
        if outside:
            self.api_deck_state = 'discarded'
            return f'API deck not used: opponent already played {outside}, which is not in it'
        for card in cards:
            self._register(opponent, card)
        self.api_deck = set(cards)
        self.opponent_source = 'api'
        self.api_deck_state = 'trusted'
        return "API deck taken as the opponent's deck until a card contradicts it"

    def _discard_api_deck(self, card_id: int) -> None:
        tracker, opponent = (self._tracker(), 1 - self.actor_owner)
        keep = set(self.opponent_seen)
        for card in list(tracker._card_states[opponent]):
            if card not in keep and card != card_id:
                del tracker._card_states[opponent][card]
        tracker.decks[opponent] = tuple((c for c in tracker.decks[opponent] if c in keep))
        self.opponent_source = 'learned'
        self.api_deck_state = 'discarded'
        self.api_deck = set()
        self.messages.append(f'opponent played {card_id}, not in their API deck - API deck discarded, learning from play only')

    def _see(self, owner: int, card_id: int) -> str | None:
        if owner != self.actor_owner and self.opponent_source == 'api' and (card_id not in self.api_deck):
            self._discard_api_deck(card_id)
        reason = self._register(owner, card_id)
        if reason is None and owner != self.actor_owner and (card_id not in self.opponent_seen):
            self.opponent_seen.append(card_id)
        return reason

    def attribute_opponent_abilities(self, plays, opponent_player: dict | None) -> list[str]:
        from firstlight_obs import ability_by_card, hero_card_by_character
        tracker = self._tracker()
        if tracker is None:
            return []
        opponent = 1 - self.actor_owner
        heroes = hero_card_by_character()
        controllers = []
        for raw in (opponent_player or {}).get('abilities') or ():
            card = heroes.get(int(raw.get('character_id') or 0) & 4294967295)
            if card is not None:
                controllers.append((card, int(raw.get('charges', -1))))
        notes = []
        for play in plays or ():
            if play.get('kind') != 'ability' or int(play.get('side', -1)) != opponent:
                continue
            key = ('ability', play.get('issue_tick'), play.get('seq'))
            if key in self._processed:
                continue
            candidates = sorted({card for card, _ in controllers})
            if len(candidates) > 1:
                spent = sorted({card for card, charges in controllers if charges == 0} - self._attributed_abilities)
                candidates = spent if len(spent) == 1 else candidates
            if len(candidates) != 1:
                if not controllers:
                    continue
                self._processed.add(key)
                notes.append(f"opponent ability at t={play['tick'] / 20:.1f}s could not be joined to one hero {candidates} - not charged to their elixir")
                continue
            self._processed.add(key)
            card = candidates[0]
            joined = ability_by_card().get(card)
            if joined is None:
                notes.append(f'opponent hero {card} has no FirstLight ability - not charged')
                continue
            _ability_id, spec = joined
            cost = getattr(spec, 'elixir_cost', None)
            if cost is None:
                notes.append(f'opponent hero {card}: ability cost unknown - not charged')
                continue
            self._see(opponent, card)
            charges = int(getattr(spec, 'charges', None) or 1)
            cooldown_ms = int(getattr(spec, 'cooldown_ms', None) or 0) or 50
            tracker.ability_cost_by_owner_card[opponent].setdefault(card, float(cost))
            tracker.ability_cooldown_ticks_by_owner_card[opponent].setdefault(card, max(1, -(-cooldown_ms // 50)))
            tracker.ability_max_charges_by_owner_card[opponent].setdefault(card, charges)
            self._attributed_abilities.add(card)
            play['ability_card'] = card
            play['ability_cost'] = float(cost)
            from firstlight_obs import CARDS
            name = CARDS.get(card, {}).get('display_name') or card
            notes.append(f"opponent used {name} hero ability at t={play['tick'] / 20:.1f}s - {float(cost):g} elixir charged to them")
        return notes

    def register_plays(self, plays, revealed=None) -> list[tuple[int, int, str]]:
        if self.session is None:
            return []
        refused = []
        opponent = 1 - self.actor_owner
        for play in plays or ():
            if play.get('kind', 'card') != 'card':
                continue
            side, card_id = (int(play['side']), int(play['card_id']))
            key = ('play', side, play.get('issue_tick'), play.get('seq'), card_id, play['tick'])
            if key in self._processed:
                continue
            self._processed.add(key)
            reason = self._see(side, card_id) if side == opponent else self._register(side, card_id)
            if reason is not None:
                refused.append((side, card_id, reason))
        for card_id in (revealed or {}).get(opponent, ()):
            key = ('reveal', opponent, int(card_id))
            if key in self._processed:
                continue
            self._processed.add(key)
            reason = self._see(opponent, int(card_id))
            if reason is not None:
                refused.append((opponent, int(card_id), reason))
        self.refused.extend(refused)
        return refused

    def tracked_decks(self) -> dict[int, tuple[int, ...]]:
        tracker = self._tracker()
        if tracker is None:
            return {}
        return {owner: tuple(tracker._card_states[owner]) for owner in (0, 1)}

    def hand_forms(self, deck, form_flags, evo_progress=None, evo_required: dict | None=None) -> dict[int, int]:
        forms: dict[int, int] = {}
        if not deck or not form_flags or len(form_flags) != len(deck):
            return forms
        tracker = getattr(getattr(self.session, 'tensorizer', None), 'tracker', None)
        memory = list(evo_progress) if evo_progress and len(evo_progress) == len(deck) else None
        if memory is not None:
            from native_runner.training.v4.factory import production_semantic_bundle
            specs = production_semantic_bundle().card_specs
        for slot, (card_id, flag) in enumerate(zip(deck, form_flags)):
            flag = int(flag or 0)
            if flag & 2:
                forms[int(card_id)] = 2
            elif flag & 1 and memory is not None:
                spec = specs.get(int(card_id))
                evolution = getattr(spec, 'evolution', None) if spec is not None else None
                required = int(evolution.cycle_required) if evolution is not None else None
                required = int((evo_required or {}).get(int(card_id), required or 0)) or None
                forms[int(card_id)] = 1 if required and int(memory[slot]) >= required else 0
            elif flag & 1 and tracker is not None:
                try:
                    ready = tracker.card_state(self.actor_owner, int(card_id)).evolution_ready
                except (KeyError, RuntimeError, ValueError):
                    ready = False
                forms[int(card_id)] = 1 if ready else 0
        return forms

    def warm_up(self) -> float:
        import time
        import firstlight_obs as FLO
        deck = [26000021, 27000000, 26000014, 26000038, 26000030, 26000010, 28000011, 28000000]
        towers = [{'address': f'0xb4000000000a{i:04x}', 'category': 1, 'kind': 0, 'side': o, 'x': x, 'y': y, 'card_id': -1, 'level': 14, 'hp': 2600, 'max_hp': 2600, 'behavior_state_raw': 0} for i, (x, y, o, _k) in enumerate(FLO.TOWERS)]

        def frame(tick):
            players = [{'side': s, 'elixir_raw': 70000, 'deck_card_ids': deck, 'deck_form_flags': [0] * 8, 'hand_deck_indices': [0, 1, 2, 3] if s == 0 else [-1] * 4, 'cycle_deck_indices': [4, 5, 6, 7] if s == 0 else [], 'next_deck_index': 4 if s == 0 else -1} for s in (0, 1)]
            return {'game_tick': tick, 'battle_active': True, 'players': players, 'entities': [dict(t) for t in towers], 'chain': {'battle': 'warm-up'}}
        started = time.time()
        observation, battle = FLO.build(frame(0), {'local_side': 0}, 'warm-up')
        self.start_battle(deck, deck, 0, observation, {0: 7.0, 1: 7.0})
        for tick in (90, 95, 100):
            observation, battle = FLO.build(frame(tick), {'local_side': 0}, 'warm-up', battle=battle)
            self.decide(observation)
        self.end_battle()
        return (time.time() - started) * 1000.0

    def turn_tick(self, tick: int) -> int:
        return int(tick) - int(tick) % self.decision_ticks

    def observe(self, observation) -> None:
        if self.session is not None:
            self.session.tensorizer.tensorize(observation, validate=False)

    def decide(self, observation):
        if self.session is None:
            return []
        decision = self.session.decide(observation)
        actions = getattr(getattr(decision, 'decoded', None), 'actions', ()) or ()
        moves = []
        for a in actions:
            move = Move((a.kind, a.hand_slot, a.card_id, a.target_grid, int(getattr(a, 'execute_offset_ticks', 0) or 0)))
            move.source_entity = getattr(a, 'source_entity', None)
            move.ability_id = getattr(a, 'ability_id', None)
            moves.append(move)
        moves.sort(key=lambda move: move[4])
        return moves

    def end_battle(self) -> None:
        if self.session is not None:
            self.session.end_episode()
        self.session = None
