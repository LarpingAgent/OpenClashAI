from __future__ import annotations
import json
import os
import sys
from pathlib import Path
_CLONE = Path(__file__).resolve().parents[1] / 'ref-firstlight'
FIRSTLIGHT = Path(os.environ.get('FIRSTLIGHT_ROOT') or (_CLONE if (_CLONE / 'native_runner').is_dir() else Path.home() / 'Documents/GitHub/FirstLight_CR'))
if str(FIRSTLIGHT) not in sys.path:
    sys.path.insert(0, str(FIRSTLIGHT))
CLASHAI = Path(__file__).resolve().parents[1]
CARDS = {c['card_id']: c for c in json.loads((CLASHAI / 'live_card_catalog.json').read_text())['cards']}
TOWERS = ((9000, 3000, 0, 'king'), (3500, 6500, 0, 'princess_left'), (14500, 6500, 0, 'princess_right'), (9000, 29000, 1, 'king'), (3500, 25500, 1, 'princess_left'), (14500, 25500, 1, 'princess_right'))
TOWER_PRINCESS = 159000000
TICK_MS = 50
REUSE_GAP_TICKS = 40

def _identity(e: dict):
    return (e.get('side'), e.get('card_id'), e.get('data_id'))

def _health(e: dict):
    hp = e.get('hp')
    return float(hp) if isinstance(hp, (int, float)) and hp >= 0 else None
_TIMELINE = None

def timeline():
    global _TIMELINE
    if _TIMELINE is None:
        from native_runner.battle_env import STANDARD_GAME_MODE
        from native_runner.timeline import load_game_mode_timeline
        _TIMELINE = load_game_mode_timeline(STANDARD_GAME_MODE).timeline
    return _TIMELINE

def gameplay_end_tick() -> int:
    from native_runner.match_factory import NATIVE_GAMEPLAY_END_TICK
    return int(NATIVE_GAMEPLAY_END_TICK)

def regular_end_tick() -> int:
    end = gameplay_end_tick()
    low, high = (0, end)
    while low < high:
        middle = (low + high) // 2
        if timeline().phase(middle)[0] == 'normal':
            low = middle + 1
        else:
            high = middle
    return low

def battle_result(battle: 'Battle', tick: int) -> tuple[int | None, str] | None:
    if battle.start_tick is None or tick <= battle.start_tick:
        return None
    down = battle.towers_down
    kings = {TOWERS[index][2] for index in down if TOWERS[index][3] == 'king'}
    if kings:
        return (None, 'both king towers destroyed') if len(kings) == 2 else (1 - kings.pop(), 'king tower destroyed')
    crowns = {0: 0, 1: 0}
    for index in down:
        crowns[1 - TOWERS[index][2]] += 1
    if tick >= regular_end_tick() and crowns[0] != crowns[1]:
        winner = 0 if crowns[0] > crowns[1] else 1
        last_fall = max((battle.tower_down_tick.get(index, 0) for index in down))
        when = 'in overtime' if last_fall >= regular_end_tick() else 'at full time'
        return (winner, f'{crowns[winner]}-{crowns[1 - winner]} on crowns {when}')
    if tick >= gameplay_end_tick():
        return (None, f'{crowns[0]}-{crowns[1]} at the end of overtime (tiebreak on tower health)')
    return None
_GLOBAL_BY_CARD: dict[int, int] | None = None

def global_id_by_card() -> dict[int, int]:
    global _GLOBAL_BY_CARD
    if _GLOBAL_BY_CARD is None:
        from native_runner.training.v4.factory import production_semantic_bundle
        bundle = production_semantic_bundle()
        catalog = bundle.entity_archetype_catalog
        by_vocab: dict[int, int] = {}
        for global_id, vocab in catalog._runtime_vocab_by_global_id.items():
            by_vocab.setdefault(int(vocab), int(global_id))
        table: dict[int, int] = {}
        for spec in bundle.native_card_catalog.specs:
            for form in getattr(spec, 'summoned_forms', ()) or ():
                vocab = catalog.form_vocab_id(form)
                if vocab > 1 and vocab in by_vocab:
                    table[int(spec.card_id)] = by_vocab[vocab]
                    break
        _GLOBAL_BY_CARD = table
    return _GLOBAL_BY_CARD
_KNOWN_CARDS: frozenset[int] | None = None

def known_cards() -> frozenset[int]:
    global _KNOWN_CARDS
    if _KNOWN_CARDS is None:
        from native_runner.training.v4.factory import production_semantic_bundle
        from native_runner.training.v4.tensorizer import UNKNOWN_CARD_VOCAB_ID
        bundle = production_semantic_bundle()
        catalog = bundle.card_catalog
        _KNOWN_CARDS = frozenset((card_id for card_id in bundle.card_specs if catalog.vocab_id(card_id) != UNKNOWN_CARD_VOCAB_ID))
    return _KNOWN_CARDS

def public_cards(cards) -> tuple[int, ...]:
    known = known_cards()
    out: list[int] = []
    for card_id in cards or ():
        value = int(card_id)
        if value in known and value not in out:
            out.append(value)
        if len(out) == 8:
            break
    return tuple(out)
_ARCHETYPE: dict[int, tuple[int, str]] | None = None

def archetype_by_card() -> dict[int, tuple[int, str]]:
    global _ARCHETYPE
    if _ARCHETYPE is None:
        from native_runner.training.v4.factory import production_semantic_bundle
        catalog = production_semantic_bundle().entity_archetype_catalog
        table: dict[int, tuple[int, str]] = {}
        for card_id, global_id in global_id_by_card().items():
            vocab = catalog.runtime_global_vocab_id(global_id)
            metadata = catalog.metadata_for_vocab_id(vocab)
            kind = _ENTITY_KIND.get(str(metadata.child_kind))
            if metadata.child_kind_known and kind is not None:
                table[int(card_id)] = (int(global_id), kind)
        by_vocab: dict[int, int] = {}
        for global_id, vocab in catalog._runtime_vocab_by_global_id.items():
            by_vocab.setdefault(int(vocab), int(global_id))
        specs = production_semantic_bundle().card_specs
        unit_form: dict[int, str] = {}
        for card_id, spec in specs.items():
            for effect in spec.evolution.effects if spec.evolution is not None else ():
                name = effect.parameters.get('summoned_form') if effect.parameters else None
                if name:
                    unit_form[int(card_id)] = str(name)
        for info in CARDS.values():
            for form_id_key, names in (('hero_form_id', (info.get('hero_character'),)), ('evolution_form_id', (unit_form.get(int(info['card_id'])), info.get('evolution_form'), f"{info['summon_character']}_EV1" if info.get('summon_character') else None))):
                form_id = info.get(form_id_key)
                if not form_id or int(form_id) in table:
                    continue
                for form_name in names:
                    if not form_name:
                        continue
                    vocab = catalog.form_vocab_id(form_name)
                    if vocab <= 1 or vocab not in by_vocab:
                        continue
                    metadata = catalog.metadata_for_vocab_id(vocab)
                    kind = _ENTITY_KIND.get(str(metadata.child_kind))
                    if metadata.child_kind_known and kind is not None:
                        table[int(form_id)] = (by_vocab[vocab], kind)
                        break
        _ARCHETYPE = table
    return _ARCHETYPE
_ENTITY_KIND = {'character': 'troop', 'building': 'building', 'projectile': 'projectile', 'area': 'area'}
_RULESET_ID: str | None = None

def ruleset_id() -> str:
    global _RULESET_ID
    if _RULESET_ID is None:
        from native_runner.training.v4.ppo_runtime import ppo_environment_config_v4, ppo_ruleset_id_v4
        _RULESET_ID = ppo_ruleset_id_v4(ppo_environment_config_v4())
    return _RULESET_ID

class Battle:

    def __init__(self, episode_id: str):
        self.episode_id = episode_id
        self.start_tick: int | None = None
        self.ids: dict[str, int] = {}
        self.born: dict[str, int] = {}
        self.seen: dict[str, tuple] = {}
        self.next_id = 0
        self.reused = 0
        self.previous: dict[str, tuple[int, int, int]] = {}
        self.tower_max: dict[int, float] = {}
        self.tower_seen: set[int] = set()
        self.towers_down: set[int] = set()
        self.tower_hp: dict[int, float] = {}
        self.tower_down_tick: dict[int, int] = {}
        self.unreadable_hp = 0
        self.unresolved: dict[int, int] = {}
        self.form_fallbacks: set[int] = set()
        self.untracked_plays: set[tuple[int, int]] = set()
        self.unresolved_abilities: set[int] = set()

    def tick(self, raw_tick: int) -> int:
        if self.start_tick is None:
            self.start_tick = int(raw_tick)
        return max(0, int(raw_tick))

    def identify(self, address: str, tick: int, what=None, hp=None) -> tuple[int, int, int]:
        entity_id = self.ids.get(address)
        seen = self.seen.get(address)
        if entity_id is not None and seen is not None:
            last_tick, last_what, last_hp = seen
            reused = what is not None and last_what is not None and (what != last_what) or tick - last_tick > REUSE_GAP_TICKS or (hp is not None and last_hp is not None and (hp > last_hp + max(5.0, 0.02 * last_hp)))
            if reused:
                entity_id = None
                self.reused += 1
        if entity_id is None:
            self.next_id += 1
            entity_id = self.ids[address] = self.next_id
            self.born[address] = tick
        self.seen[address] = (tick, what if what is not None else seen[1] if seen else None, hp if hp is not None else seen[2] if seen else None)
        birth = self.born.get(address, tick)
        return (entity_id, max(0, tick - birth) * TICK_MS, birth)

    def velocity(self, address: str, tick: int, x: int, y: int):
        previous = self.previous.get(address)
        self.previous[address] = (tick, x, y)
        if previous is None:
            return None
        last_tick, last_x, last_y = previous
        gap = tick - last_tick
        if gap <= 0:
            return None
        return ((x - last_x) / gap, (y - last_y) / gap)

    def forget(self, live_addresses: set[str]) -> None:
        for address in [key for key in self.previous if key not in live_addresses]:
            del self.previous[address]
_PLACEMENT_CACHE: dict = {}
MIRROR_CARD_ID = 28000006

def _placement_entry(card_id: int, owner: int, lanes, towers, buildings, unknown):
    from native_runner.arena import card_placement_mask, uses_entity_deployment_center
    from native_runner.building_placement_profiles import building_placement_profile
    from native_runner.contracts import content_hash
    from native_runner.training.v4.factory import production_semantic_bundle
    spec = production_semantic_bundle().card_specs[card_id]
    profile = building_placement_profile(card_id)
    stationary = bool(spec.kind.value == 'building' and profile is not None and profile.stationary_collision_rectangle)
    tower_sig = tuple(((t.center_x_units, t.center_y_units, t.width_tiles, t.height_tiles) for t in towers)) if uses_entity_deployment_center(spec) else ()
    occupied_sig = tuple(((b.center_x_units, b.center_y_units, b.width_tiles, b.height_tiles) for b in buildings)) if stationary else ()
    unknown_sig = tuple(sorted(set(unknown))) if stationary else ()
    key = (card_id, owner, 'base', lanes, tower_sig, occupied_sig, unknown_sig)
    cached = _PLACEMENT_CACHE.get(key)
    if cached is not None:
        return cached
    artifact = card_placement_mask(spec, owner, ruleset_id=ruleset_id(), form='base', destroyed_enemy_princess_lanes=lanes, active_tower_footprints=towers, occupied_building_footprints=buildings)
    rows, accuracy, reasons, mask_id = (artifact.rows, artifact.accuracy.value, artifact.reasons, artifact.mask_id)
    if stationary and unknown_sig:
        rows = tuple((tuple((False for _ in range(18))) for _ in range(32)))
        accuracy = 'blocked'
        reasons = tuple(sorted({*artifact.reasons, 'unverified_live_building_obstacle:' + ','.join((str(v) for v in unknown_sig))}))
        mask_id = content_hash({'base_mask_id': artifact.mask_id, 'rows': rows, 'accuracy': accuracy, 'reasons': reasons})
    entry = {'card_id': card_id, 'shape': (32, 18), 'row_major': rows, 'placement_rule': artifact.rule.value, 'accuracy': accuracy, 'mask_id': mask_id, 'algorithm': artifact.algorithm, 'collision_radius_units': artifact.collision_radius_units, 'footprint_width_tiles': artifact.footprint_width_tiles, 'footprint_height_tiles': artifact.footprint_height_tiles, 'model_subcell_offset': artifact.model_subcell_offset, 'form': artifact.form, 'reasons': reasons}
    if len(_PLACEMENT_CACHE) >= 4096:
        _PLACEMENT_CACHE.clear()
    _PLACEMENT_CACHE[key] = entry
    return entry

def placement_context(tower_states, frame: dict, owner: int, pending_buildings=()):
    from native_runner.arena import OccupiedFootprintV1, native_building_footprint
    from native_runner.building_placement_profiles import building_placement_profile
    from native_runner.training.v4.factory import production_semantic_bundle
    lanes = tuple(sorted({'left' if t.tower_kind == 'princess_left' else 'right' for t in tower_states if t.owner == 1 - owner and (not t.active) and (t.tower_kind in ('princess_left', 'princess_right'))}))
    towers = tuple((OccupiedFootprintV1(float(t.position[0]), float(t.position[1]), 4 if t.tower_kind == 'king' else 3, 4 if t.tower_kind == 'king' else 3, f'tower:{t.entity_id}:{t.tower_kind}') for t in tower_states if t.active))
    specs = production_semantic_bundle().card_specs
    occupied: dict = {}
    unknown: set[int] = set()
    for e in frame['entities']:
        if e['card_id'] == -1 or is_effect(e) or (e.get('hp') or 0) <= 0:
            continue
        spec = specs.get(e['card_id'])
        if spec is None or spec.kind.value != 'building':
            continue
        profile = building_placement_profile(e['card_id'])
        if profile is not None and profile.deploy_target_ready and (not profile.stationary_collision_rectangle):
            continue
        footprint = native_building_footprint(spec)
        if footprint is None:
            unknown.add(int(e['card_id']))
            continue
        signature = (e['x'], e['y'], footprint.width_tiles, footprint.height_tiles)
        occupied[signature] = OccupiedFootprintV1(float(e['x']), float(e['y']), footprint.width_tiles, footprint.height_tiles, f"building:{e['card_id']}:{e.get('address')}")
    for card_id, x, y in pending_buildings:
        spec = specs.get(int(card_id))
        if spec is None or spec.kind.value != 'building':
            continue
        profile = building_placement_profile(int(card_id))
        if profile is not None and profile.deploy_target_ready and (not profile.stationary_collision_rectangle):
            continue
        footprint = native_building_footprint(spec)
        if footprint is None:
            unknown.add(int(card_id))
            continue
        signature = (int(x), int(y), footprint.width_tiles, footprint.height_tiles)
        occupied[signature] = OccupiedFootprintV1(float(x), float(y), footprint.width_tiles, footprint.height_tiles, f'pending-building:{card_id}:{x}:{y}')
    return (lanes, towers, tuple((occupied[k] for k in sorted(occupied))), tuple(sorted(unknown)))
ABILITY_QUEUEABLE_BUTTON_STATES = frozenset((2, 4))
_ABILITY_PHASE_BY_BUTTON = {1: 'unavailable', 2: 'ready', 4: 'ready', 6: 'exhausted', 8: 'cooldown', 9: 'unavailable', 10: 'casting', 11: 'unavailable', 12: 'unavailable', 13: 'unavailable'}
_HERO_CARD_BY_CHARACTER: dict[int, int] | None = None
_ABILITY_BY_CARD: dict[int, tuple[str, object]] | None = None

def hero_card_by_character() -> dict[int, int]:
    global _HERO_CARD_BY_CHARACTER
    if _HERO_CARD_BY_CHARACTER is None:
        from native_runner.training.v4.native_actions import HERO_FORM_TO_BASE_CARD
        table: dict[int, int] = {}
        for form_id, (global_id, _kind) in archetype_by_card().items():
            base = HERO_FORM_TO_BASE_CARD.get(int(form_id))
            if base is None and 203000000 <= int(form_id) < 204000000:
                base = base_card(int(form_id))
            if base is not None:
                table[int(global_id) & 4294967295] = int(base)
        _HERO_CARD_BY_CHARACTER = table
    return _HERO_CARD_BY_CHARACTER
_ABILITY_CARD_BY_CHARACTER: dict[int, tuple[int, int]] | None = None

def ability_card_by_character() -> dict[int, tuple[int, int]]:
    global _ABILITY_CARD_BY_CHARACTER
    if _ABILITY_CARD_BY_CHARACTER is None:
        table = {character: (card, 2) for character, card in hero_card_by_character().items()}
        archetypes = archetype_by_card()
        for card in ability_by_card():
            found = archetypes.get(card)
            if found is not None:
                table.setdefault(int(found[0]) & 4294967295, (int(card), 0))
        _ABILITY_CARD_BY_CHARACTER = table
    return _ABILITY_CARD_BY_CHARACTER

def ability_by_card() -> dict[int, tuple[str, object]]:
    global _ABILITY_BY_CARD
    if _ABILITY_BY_CARD is None:
        from native_runner.training.v4.factory import production_semantic_bundle
        seen: dict[int, list] = {}
        for ability_id, spec in production_semantic_bundle().ability_specs.items():
            card = getattr(spec, 'source_card_id', None)
            if card is not None:
                seen.setdefault(int(card), []).append((str(ability_id), spec))
        _ABILITY_BY_CARD = {card: rows[0] for card, rows in seen.items() if len(rows) == 1}
    return _ABILITY_BY_CARD

def _state_provenance(fields, filled: dict, tick: int, notes: tuple[str, ...]):
    from native_runner.contracts import SemanticEvidenceLevel, SemanticProvenanceV1
    evidence = dict(SemanticProvenanceV1.unknown_all(fields).field_evidence)
    sources = {}
    for name, (level, origin) in filled.items():
        evidence[name] = level
        sources[name] = origin
    return SemanticProvenanceV1(field_evidence=evidence, source_fields=sources, observed_tick=tick, notes=notes)

def own_runtime_states(player: dict, entities, side: int, tick: int, battle, evo_required: dict | None=None):
    from native_runner.contracts import ABILITY_RUNTIME_STATE_FIELDS, EVOLUTION_RUNTIME_STATE_FIELDS, AbilityPhase, AbilityRuntimeStateV1, EvolutionPhase, EvolutionRuntimeStateV1, SemanticEvidenceLevel
    from native_runner.training.v4.factory import production_semantic_bundle
    native = SemanticEvidenceLevel.NATIVE_DERIVED
    static = SemanticEvidenceLevel.STATIC_DECLARED
    abilities = []
    heroes = hero_card_by_character()
    by_card = ability_by_card()
    for raw in player.get('abilities') or ():
        character = int(raw.get('character_id') or 0) & 4294967295
        if not character:
            continue
        card = heroes.get(character)
        joined = by_card.get(card) if card is not None else None
        if joined is None:
            battle.unresolved_abilities.add(character)
            continue
        ability_id, spec = joined
        sources = [e.entity_id for e in entities if e.owner == side and int(e.native_data_global_id or 0) & 4294967295 == character]
        source_entity = sources[0] if len(sources) == 1 else None
        button = int(raw.get('button', 0))
        phase = AbilityPhase(_ABILITY_PHASE_BY_BUTTON.get(button, 'unknown'))
        charges_raw = int(raw.get('charges', -1))
        cost = getattr(spec, 'elixir_cost', None)
        filled = {'phase': (native if phase != AbilityPhase.UNKNOWN else SemanticEvidenceLevel.UNKNOWN, ('controller+0x98 button state',)), 'available': (native, ('controller+0x98 button state',)), 'cooldown_ms': (native, ('controller+0x7c',)), 'remaining_cooldown_ms': (native, ('controller+0x78',)), 'charges': (native, ('controller+0x80',))}
        if cost is not None:
            filled['elixir_cost'] = (static, ('AbilitySpecV1.elixir_cost',))
        if source_entity is not None:
            filled['source_entity'] = (native, ('live unit with the controller character',))
        abilities.append(AbilityRuntimeStateV1(ability_id=ability_id, source_entity=source_entity, phase=phase, elixir_cost=float(cost) if cost is not None else None, cooldown_ms=int(raw.get('configured_ms', 0)), remaining_cooldown_ms=max(0, int(raw.get('cooldown_ms', 0))), charges=None if charges_raw == -1 else charges_raw, available=button in ABILITY_QUEUEABLE_BUTTON_STATES, attributes={'controller_slot': int(raw['controller_slot']), 'source_card_id': int(card), 'button_state': button, 'selected_character_data_global_id': character, 'remaining_charges_raw': charges_raw, 'classification': 'exact_catalog_runtime_join'}, provenance=_state_provenance(ABILITY_RUNTIME_STATE_FIELDS, filled, tick, (f'raw ability enum={button}',))))
    evolutions = []
    deck = player.get('deck_card_ids') or []
    flags = player.get('deck_form_flags') or []
    progress = player.get('evo_progress') or []
    specs = production_semantic_bundle().card_specs
    if len(progress) == len(deck) == len(flags) == 8:
        for slot, (card, flag, value) in enumerate(zip(deck, flags, progress)):
            spec = specs.get(int(card))
            evolution = getattr(spec, 'evolution', None) if spec is not None else None
            if not int(flag or 0) & 1 or evolution is None or (not evolution.cycle_required):
                continue
            required = int((evo_required or {}).get(int(card), evolution.cycle_required))
            value = max(0, int(value))
            ready = value >= required
            phase = EvolutionPhase.READY if ready else EvolutionPhase.BASE if value == 0 else EvolutionPhase.CYCLING
            filled = {name: (native, ('player+0x2e8 progress vector',)) for name in ('deck_slot', 'phase', 'cycle_required', 'cycle_remaining', 'ready', 'deployments_in_cycle')}
            filled['base_form_id'] = (static, ('CardSpecV1.evolution.base_form_id',))
            filled['next_form_id'] = (static, ('CardSpecV1.evolution.evolution_form_id',))
            evolutions.append(EvolutionRuntimeStateV1(card_id=int(card), deck_slot=slot, phase=phase, base_form_id=evolution.base_form_id, next_form_id=evolution.evolution_form_id, cycle_required=required, cycle_remaining=max(0, required - value), ready=ready, deployments_in_cycle=value, attributes={'raw_progress': value, 'classification': 'exact_catalog_runtime_join'}, provenance=_state_provenance(EVOLUTION_RUNTIME_STATE_FIELDS, filled, tick, ())))
    return (tuple(abilities), tuple(evolutions))

def screen_view(player: dict, sent_cards, strict: bool=True, deal_rule: bool=False) -> dict:
    from native_runner.training.v4.factory import production_semantic_bundle
    specs = production_semantic_bundle().card_specs
    deck = list(player.get('deck_card_ids') or [])
    hand = list(player.get('hand_deck_indices') or [])
    cycle = list(player.get('cycle_deck_indices') or [])
    elixir = int(player.get('elixir_raw') or 0)
    dealt = [slot >= 0 for slot in hand]
    for position, slot in enumerate(hand):
        if slot < 0 and len(cycle) > 4:
            hand[position] = cycle.pop(0)
    for card in sent_cards:
        slot = deck.index(int(card)) if int(card) in deck else None
        if slot is None or slot not in hand:
            if strict:
                raise ValueError(f'sent card {card} is not in the hand')
            continue
        position = hand.index(slot)
        hand[position] = cycle.pop(0)
        dealt[position] = False
        cycle.append(slot)
        spec = specs.get(int(card))
        elixir -= int(round(float(getattr(spec, 'elixir_cost', 0) or 0) * 10000))
    view = {**player, 'hand_deck_indices': hand, 'cycle_deck_indices': cycle, 'next_deck_index': cycle[0] if cycle else -1, 'elixir_raw': max(0, elixir)}
    if deal_rule:
        view['hand_dealt'] = dealt
    return view

def legal_ability_sources(abilities, elixir: float, pending=()) -> tuple[int, ...]:
    legal = []
    for state in abilities:
        if state.source_entity is None or state.source_entity in pending or state.phase.value != 'ready' or (state.available is not True) or ((state.remaining_cooldown_ms or 0) != 0) or (state.charges is not None and state.charges <= 0) or (state.elixir_cost is None) or (state.elixir_cost > elixir):
            continue
        legal.append(int(state.source_entity))
    return tuple(sorted(set(legal)))

def touch_window_raw(tick: int, effective_raw: float, bins: int=5) -> tuple[float, ...]:
    rate = float(timeline().elixir_rate(int(tick)).raw_per_tick)
    start = float(effective_raw)
    return tuple((max(start, min(100000.0, start + rate * k)) for k in range(bins)))

def earliest_bin(cost_raw: float, window, spent_raw: float=0.0) -> int | None:
    for k, value in enumerate(window):
        if cost_raw <= value - spent_raw + 0.5:
            return k
    return None

def action_mask(frame: dict, side: int, elixir: float, reserved: float=0.0, tower_states=(), hand_forms: dict | None=None, abilities=(), pending_ability_sources=(), lead_ticks: int=0, tick: int=0, touch_window: bool=False, pending_slots=(), pending_buildings=()):
    from native_runner.contracts import ActionKind, ActionMaskV1
    from native_runner.training.v4.factory import production_semantic_bundle
    specs = production_semantic_bundle().card_specs
    available = max(0.0, elixir - max(0.0, reserved))
    if lead_ticks > 0:
        per_tick = float(timeline().elixir_rate(tick).raw_per_tick) / 10000.0
        available = min(10.0, available + per_tick * lead_ticks)
    lanes, towers, buildings, unknown = placement_context(tower_states, frame, side, pending_buildings)
    window = touch_window_raw(tick, round(available * 10000)) if touch_window else None
    from_bin: dict[str, int | None] = {}
    player = next((p for p in frame['players'] if p['side'] == side), None)
    slots: list[bool] = [False, False, False, False]
    masks: dict[str, dict] = {}
    reasons: dict[str, object] = {}
    if player:
        deck = player.get('deck_card_ids') or []
        dealt = player.get('hand_dealt')
        for position, index in enumerate(player.get('hand_deck_indices') or []):
            if position > 3 or not (deck and 0 <= index < len(deck)):
                continue
            card_id = int(deck[index])
            spec = specs.get(card_id)
            if spec is None or spec.elixir_cost is None:
                reasons[str(position)] = 'card_spec_unavailable'
                continue
            if card_id == MIRROR_CARD_ID:
                reasons[str(position)] = 'mirror_unsupported'
                continue
            cost = float(spec.elixir_cost)
            form = int((hand_forms or {}).get(card_id, 0))
            base = _placement_entry(card_id, side, lanes, towers, buildings, unknown)
            entry = {**base, 'visible_card_id': card_id, 'effective_card_id': card_id, 'native_effective_card_id': card_id, 'effective_cost': cost, 'form_code': form, 'native_form_code': form, 'source_native_hand_slot': position}
            masks[str(position)] = entry
            affordable = cost <= available if window is None else earliest_bin(round(cost * 10000), window) is not None
            if window is not None:
                from_bin[str(position)] = earliest_bin(round(cost * 10000), window)
            if position in pending_slots:
                reasons[str(position)] = 'pending_execution'
            elif dealt is not None and (not dealt[position]):
                reasons[str(position)] = 'not_dealt'
            elif not affordable:
                reasons[str(position)] = 'insufficient_elixir'
            elif not any((any(row) for row in entry['row_major'])):
                reasons[str(position)] = 'no_legal_placement'
            else:
                reasons[str(position)] = 'legal'
                slots[position] = True
    ability_elixir = available if window is None else window[-1] / 10000.0 + 0.5 / 10000.0
    ability_sources = legal_ability_sources(abilities, ability_elixir, pending_ability_sources)
    kinds = {ActionKind.WAIT.value: True, ActionKind.PLAY_CARD.value: any(slots), ActionKind.ACTIVATE_ABILITY.value: bool(ability_sources)}
    extra = {}
    if window is not None:
        extra = {'raw_elixir': elixir, 'touch_window_elixir': tuple((v / 10000.0 for v in window)), 'elixir_regen_per_tick': float(timeline().elixir_rate(int(tick)).raw_per_tick) / 10000.0, 'affordable_from_bin': {'slots': from_bin, 'abilities': {str(s.source_entity): earliest_bin(round(float(s.elixir_cost) * 10000), window) for s in abilities if s.source_entity is not None and s.elixir_cost is not None}}, 'pending_action_count': len(pending_slots) + len(tuple(pending_ability_sources))}
    return ActionMaskV1(kinds=kinds, hand_slots=tuple(slots), placement_masks=masks, ability_sources=ability_sources, reasons={**reasons, 'effective_elixir': available, 'reserved_elixir': max(0.0, reserved), **extra})
_UNTAG = 72057594037927935
_ARCHETYPE_BY_DATA: dict[int, tuple[int, str] | None] = {}

def _addr(value) -> int | None:
    try:
        return int(str(value), 16) & _UNTAG
    except (TypeError, ValueError):
        return None
_CARD_BY_ARCHETYPE: dict[int, int] | None = None

def card_of_unit(global_id: int, fallback: int) -> int:
    global _CARD_BY_ARCHETYPE
    if _CARD_BY_ARCHETYPE is None:
        _CARD_BY_ARCHETYPE = {}
        for card, (gid, _kind) in sorted(archetype_by_card().items()):
            _CARD_BY_ARCHETYPE.setdefault(int(gid), int(card))
    return _CARD_BY_ARCHETYPE.get(int(global_id), int(fallback))

def is_tower(e: dict) -> bool:
    return e.get('card_id') == -1 and e.get('kind', 12) != 0

def is_effect(e: dict) -> bool:
    return e.get('kind') == 0

def archetype_by_data(data_id: int) -> tuple[int, str] | None:
    data_id = int(data_id) & 4294967295
    if data_id not in _ARCHETYPE_BY_DATA:
        from native_runner.training.v4.factory import production_semantic_bundle
        catalog = production_semantic_bundle().entity_archetype_catalog
        result = None
        vocab = catalog.runtime_global_vocab_id(data_id) if data_id else 1
        if vocab > 1:
            metadata = catalog.metadata_for_vocab_id(vocab)
            kind = _ENTITY_KIND.get(str(metadata.child_kind))
            if metadata.child_kind_known and kind is not None:
                result = (data_id, kind)
        _ARCHETYPE_BY_DATA[data_id] = result
    return _ARCHETYPE_BY_DATA[data_id]
_BASE_CARD: dict[int, int] | None = None

def base_card(card_id: int) -> int:
    global _BASE_CARD
    if _BASE_CARD is None:
        table = {}
        for info in CARDS.values():
            for key in ('hero_form_id', 'evolution_form_id'):
                if info.get(key):
                    table[int(info[key])] = int(info['card_id'])
        _BASE_CARD = table
    return _BASE_CARD.get(int(card_id), int(card_id))

def _hit_speed(card_id: int) -> int | None:
    from native_runner.training.v4.factory import production_semantic_bundle
    spec = production_semantic_bundle().card_specs.get(base_card(card_id))
    value = getattr(spec, 'hit_speed_ms', None) if spec is not None else None
    return int(value) if value else None

def troop_runtime(e: dict, entity_id: int, tick: int, target_id: int | None, target_known: bool, hit_speed: int | None):
    from dataclasses import replace
    from native_runner import phase_runtime as P
    from native_runner.contracts import AttackPhase
    key = (int(entity_id), 0, 0)
    attack = movement = deployment = None
    if e.get('has_attack'):
        timeline = max(0, int(e.get('atk_timeline', 0)))
        load = max(0, int(e.get('atk_load', 0)))
        stage = int(e.get('atk_stage', -1))
        raw = P.AttackRuntimeRaw(entity_key=key, tick=tick, target_validated=target_known, target_entity=target_id, attack_sequence_stage=stage if 0 <= stage <= 255 else None, attack_timeline_ms=timeline, load_remaining_ms=load, hit_speed_ms=hit_speed, attack_dash_time_ms=0 if hit_speed else None, attack_step_native_ms=P.SIMULATION_TICK_MS, hook_set_attested=True)
        attack = P.resolve_attack_runtime(raw).state
        if attack.phase == AttackPhase.UNKNOWN and target_id is not None and (load == 0) and (timeline > 0) and hit_speed:
            provenance = attack.provenance
            notes = tuple(getattr(provenance, 'notes', ()) or ()) + ('windup inferred from snapshot (target set, load 0, timeline running); no attack-start hook on the external reader',)
            attack = replace(attack, phase=AttackPhase.WINDUP, phase_remaining_ms=hit_speed - timeline % hit_speed, provenance=replace(provenance, notes=notes))
    if e.get('has_move'):
        charge = int(e.get('charge', -1))
        movement = P.resolve_movement_runtime(P.MovementRuntimeRaw(entity_key=key, tick=tick, component_validated=True, hook_set_attested=False, movement_delta=None, effective_speed=None, speed_input=None, speed_after_effects=None, classic_charge_progress=charge if charge >= -1 else None, classic_charge_speed_multiplier=None)).to_mapping()
    remaining = e.get('deploy_remaining')
    if remaining is not None and int(remaining) >= 0:
        deployment = P.resolve_deployment_runtime(P.DeploymentRuntimeRaw(tick=tick, component_validated=True, remaining_native_ms=int(remaining), previous_remaining_native_ms=None, configured_deploy_time_ms=None, uses_effect_scaled_step=None, observed_step_native_ms=None)).to_mapping()
    return (attack, movement, deployment)

def projectile_state(e: dict, global_id: int, entity_id: int, velocity, tick: int):
    from native_runner.contracts import PROJECTILE_STATE_FIELDS, ProjectilePhase, ProjectileStateV1, SemanticEvidenceLevel
    derived = SemanticEvidenceLevel.NATIVE_DERIVED
    card = e['card_id'] if e.get('card_id', -1) > 0 else None
    filled = {'phase': (derived, ('object present in the battle entity list',))}
    if velocity is not None:
        filled['velocity'] = (derived, ('position delta / tick delta',))
    if card is not None:
        filled['source_card_id'] = (derived, ('object +0xac',))
    return ProjectileStateV1(projectile_id=f'projectile:{entity_id}:{global_id}', phase=ProjectilePhase.IN_FLIGHT, source_card_id=card, velocity=velocity, attributes={'native_projectile_data_global_id': int(global_id), 'terminal_reason': 'unknown'}, provenance=_state_provenance(PROJECTILE_STATE_FIELDS, filled, tick, ('external read-only reader; destination not read',)))

def runtime_provenance(fields, attack, movement, deployment, tick: int, projectile=None):
    from native_runner.contracts import SemanticEvidenceLevel, SemanticProvenanceV1
    base = SemanticProvenanceV1.unknown_all(fields)
    evidence = dict(base.field_evidence)
    sources: dict[str, tuple[str, ...]] = {}
    for name, value, origin in (('attack_state', attack, ('attack component +0x10/+0x20/+0x24/+0x28',)), ('movement_runtime', movement, ('movement component +0x1e0',)), ('deployment_runtime', deployment, ('object +0x15c',)), ('projectile_state', projectile, ('object +0x48 ProjectileData, frame deltas',))):
        if value is not None and name in evidence:
            evidence[name] = SemanticEvidenceLevel.NATIVE_AUTHORITATIVE
            sources[name] = origin
    return SemanticProvenanceV1(field_evidence=evidence, source_fields=sources, observed_tick=tick, notes=('external read-only reader; component layout per FirstLight probe headers',))
EVENT_WINDOW_TICKS = 45 * 20

def play_events(plays, tick: int, decks: dict | None, battle):
    from native_runner.contracts import EventV1
    from native_runner.training.v4.factory import production_semantic_bundle
    specs = production_semantic_bundle().card_specs
    events = []
    seen_commands = set()
    for play in plays or ():
        if not tick - EVENT_WINDOW_TICKS <= play['tick'] <= tick:
            continue
        command = (play.get('side'), play.get('issue_tick'), play.get('seq'))
        if play.get('issue_tick') is not None:
            if command in seen_commands:
                continue
            seen_commands.add(command)
        if play.get('kind') == 'ability' and play.get('ability_card') is not None:
            owner, hero = (int(play['side']), int(play['ability_card']))
            events.append(EventV1(tick=int(play['tick']), event_type='ability_activation', owner=owner, card_id=hero, data={'source_card_id': hero, 'fair_ability_activation_exact': True, 'native_event_id': f"{play.get('issue_tick')}:{play.get('seq')}:{owner}", 'source': 'native_command_queue'}))
            continue
        if play.get('kind', 'card') != 'card':
            continue
        card_id, side = (int(play['card_id']), int(play['side']))
        if card_id == MIRROR_CARD_ID or (decks is not None and card_id not in decks.get(side, ())):
            battle.untracked_plays.add((side, card_id))
            continue
        spec = specs.get(card_id)
        if spec is None or spec.elixir_cost is None:
            battle.untracked_plays.add((side, card_id))
            continue
        form_code = int(play.get('form_code') or 0)
        position = None
        if play.get('x') is not None and play.get('y') is not None:
            position = (float(play['x']), float(play['y']))
        events.append(EventV1(tick=int(play['tick']), event_type='action_executed', owner=side, card_id=card_id, position=position, data={'native_sequence': play.get('seq'), 'native_event_id': f"{play.get('issue_tick')}:{play.get('seq')}:{side}", 'visible_card_id': card_id, 'effective_card_id': card_id, 'native_effective_card_id': card_id, 'effective_cost': float(spec.elixir_cost), 'form_code': form_code, 'native_form_code': form_code, 'source': 'native_command_queue'}))
    events.sort(key=lambda event: (event.tick, event.owner or 0))
    return tuple(events)

def pending_actions(pending, side: int, tick: int):
    from native_runner.arena import cell_to_world
    from native_runner.contracts import ActionKind, ActionV1, PendingActionV1, TargetKind
    actions, slots, buildings = ([], [], [])
    for index, item in enumerate(pending or ()):
        requested = min(int(item.get('requested_tick', tick)), int(tick))
        expected = max(int(item.get('expected_tick', tick)), requested)
        if item.get('kind', 'card') == 'ability':
            if item.get('source_entity') is None:
                continue
            action = ActionV1(owner=side, kind=ActionKind.ACTIVATE_ABILITY, source_entity=int(item['source_entity']), ability_id=item.get('ability_id'), action_id=f"pending-ability-{item.get('id', index)}")
        else:
            slot, (column, row) = (item.get('hand_slot'), item['grid'])
            if slot is None or not 0 <= int(slot) < 4:
                continue
            action = ActionV1(owner=side, kind=ActionKind.PLAY_CARD, hand_slot=int(slot), card_id=int(item['card_id']), target_kind=TargetKind.GRID, target_grid=(int(column), int(row)), subcell_offset=(0.0, 0.0), execute_offset_ticks=expected - requested, action_id=f"pending-card-{item.get('id', index)}")
            slots.append(int(slot))
            buildings.append((int(item['card_id']), *cell_to_world((int(column), int(row)))))
        actions.append(PendingActionV1(action=action, requested_tick=requested, expected_execution_tick=expected))
    return (tuple(actions), tuple(slots), tuple(buildings))

def build(frame: dict, health: dict, episode_id: str, deduced: dict | None=None, revealed: dict | None=None, battle: Battle | None=None, reserved: float=0.0, plays=None, decks: dict | None=None, hand_forms: dict | None=None, pending_ability_sources=(), evo_required: dict | None=None, elixir_lead_ticks: int=0, pending=(), touch_window: bool=False):
    from native_runner.contracts import PLAYER_RUNTIME_SEMANTIC_FIELDS, SemanticEvidenceLevel, ENTITY_RUNTIME_SEMANTIC_FIELDS, TOWER_RUNTIME_SEMANTIC_FIELDS, CausalGroupKind, CausalGroupRefV1, EntityStateV1, ObservationTier, ObservationV1, PlayerStateV1, TimeStateV1, TowerStateV1
    revealed = revealed or {}
    side = health.get('local_side')
    if battle is None or battle.episode_id != episode_id:
        battle = Battle(episode_id)
    tick = battle.tick(frame['game_tick'])
    live = {(e['x'], e['y']): e for e in frame['entities'] if is_tower(e)}
    phase, multiplier = timeline().phase(tick)
    remaining = max(0, gameplay_end_tick() - tick) * TICK_MS
    towers = []
    tower_rows: list = []
    id_by_address: dict[int, int] = {}
    crowns = {0: 0, 1: 0}
    destroyed: set[int] = set()
    tower_ids: dict[int, list[int]] = {0: [], 1: []}
    for index, (x, y, owner, kind) in enumerate(TOWERS):
        found = live.get((x, y))
        entity_id = 5000000 + index
        tower_ids[owner].append(entity_id)
        if found and float(found.get('hp', 0)) >= 0:
            battle.tower_seen.add(index)
            if float(found.get('max_hp') or 1) > 0:
                battle.tower_max[index] = float(found.get('max_hp') or 1)
            hitpoints = float(found.get('hp', 0))
            battle.tower_hp[index] = hitpoints
        elif found:
            hitpoints = battle.tower_hp.get(index, battle.tower_max.get(index, 1.0))
        else:
            hitpoints = 0.0 if index in battle.tower_seen else float(battle.tower_max.get(index, 1))
        maximum = battle.tower_max.get(index, 1.0) or 1.0
        active = hitpoints > 0
        if not active and index in battle.tower_seen:
            crowns[1 - owner] += 1
            destroyed.add(index)
        tower_rows.append((found, dict(entity_id=entity_id, owner=owner, tower_kind=kind, position=(float(x), float(y)), tower_troop_id=None if kind == 'king' else TOWER_PRINCESS, hitpoints=hitpoints, max_hitpoints=maximum, active=active)))
        if found and _addr(found.get('address')) is not None:
            id_by_address[_addr(found['address'])] = entity_id
    battle.towers_down = destroyed
    for index in list(battle.tower_down_tick):
        if index not in destroyed:
            del battle.tower_down_tick[index]
    for index in destroyed:
        battle.tower_down_tick.setdefault(index, tick)
    archetypes = archetype_by_card()
    entities = []
    addresses: set[str] = set()

    def resolve(e: dict):
        if e.get('data_id'):
            found = archetype_by_data(e['data_id'])
            if found is not None:
                return found
        if is_effect(e) or e.get('card_id', -1) == -1:
            return None
        card_id = e['card_id']
        found = archetypes.get(card_id)
        if found is None and base_card(card_id) != card_id:
            found = archetypes.get(base_card(card_id))
            if found is not None:
                battle.form_fallbacks.add(card_id)
        return found
    for e in frame['entities']:
        if not is_tower(e) and resolve(e) is not None and (_addr(e.get('address')) is not None):
            known_id, _age, _birth = battle.identify(str(e['address']), tick, _identity(e), _health(e))
            id_by_address[_addr(e['address'])] = known_id

    def target_of(e: dict) -> tuple[int | None, bool]:
        raw_target = _addr(e.get('target') or '0x0') or 0
        if raw_target == 0:
            return (None, True)
        found_id = id_by_address.get(raw_target)
        return (found_id, found_id is not None)
    for e in frame['entities']:
        if is_tower(e):
            continue
        if not is_effect(e) and (e.get('hp', 0) < 0 or e.get('max_hp', 0) < 0):
            battle.unreadable_hp += 1
            continue
        resolved = resolve(e)
        if resolved is None:
            key = e['card_id'] if e['card_id'] != -1 else -int(e.get('data_id') or 0)
            battle.unresolved[key] = battle.unresolved.get(key, 0) + 1
            continue
        global_id, kind = resolved
        address = str(e.get('address') or f"{e['x']}:{e['y']}:{e['card_id']}")
        addresses.add(address)
        entity_id, age_ms, birth = battle.identify(address, tick, _identity(e), _health(e))
        if _addr(address) is not None:
            id_by_address[_addr(address)] = entity_id
        if is_effect(e):
            card = e['card_id'] if e['card_id'] != -1 else None
            velocity = battle.velocity(address, tick, e['x'], e['y'])
            projectile = projectile_state(e, global_id, entity_id, velocity, tick) if kind == 'projectile' else None
            entities.append(EntityStateV1(native_data_global_id=global_id, entity_id=entity_id, owner=e['side'], card_id=card, entity_kind=kind, position=(float(e['x']), float(e['y'])), velocity=velocity, projectile_state=projectile, age_ms=age_ms, visible=True, causal_group=CausalGroupRefV1(kind=CausalGroupKind.VOLLEY if kind == 'projectile' else CausalGroupKind.PERSISTENT_EFFECT, handle=f"{e['side']}:{card}:{global_id}:{birth}", source_card_id=card), runtime_provenance=runtime_provenance(ENTITY_RUNTIME_SEMANTIC_FIELDS, None, None, None, tick, projectile)))
            continue
        target_id, target_known = target_of(e)
        attack, movement, deployment = troop_runtime(e, entity_id, tick, target_id, target_known, _hit_speed(card_of_unit(global_id, e['card_id'])))
        group = CausalGroupRefV1(kind=CausalGroupKind.PERSISTENT_EFFECT if kind in ('area', 'effect') else CausalGroupKind.VOLLEY if kind == 'projectile' else CausalGroupKind.DEPLOYMENT, handle=f"{e['side']}:{e['card_id']}:{birth}", source_card_id=int(e['card_id']))
        entities.append(EntityStateV1(native_data_global_id=global_id, entity_id=entity_id, owner=e['side'], card_id=e['card_id'], entity_kind=kind, position=(float(e['x']), float(e['y'])), velocity=battle.velocity(address, tick, e['x'], e['y']), hitpoints=float(e['hp']), max_hitpoints=float(e['max_hp'] or 1), age_ms=age_ms, visible=True, causal_group=group, visible_target=target_id, attack_state=attack, movement_runtime=movement, deployment_runtime=deployment, runtime_provenance=runtime_provenance(ENTITY_RUNTIME_SEMANTIC_FIELDS, attack, movement, deployment, tick)))
    battle.forget(addresses)
    for found, fields in tower_rows:
        attack = None
        target_id = None
        if found and found.get('has_attack'):
            target_id, target_known = target_of(found)
            attack, _movement, _deployment = troop_runtime(found, fields['entity_id'], tick, target_id, target_known, None)
        towers.append(TowerStateV1(**fields, visible_target=target_id, attack_state=attack, runtime_provenance=runtime_provenance(TOWER_RUNTIME_SEMANTIC_FIELDS, attack, None, None, tick)))
    own_elixir = next((p['elixir_raw'] / 10000.0 for p in frame['players'] if p['side'] == side), 0.0)
    players = []
    own_abilities: tuple = ()
    for p in frame['players']:
        deck = p.get('deck_card_ids') or []
        readable = p['side'] == side and any((i >= 0 for i in p['hand_deck_indices']))
        hand_slots = p['hand_deck_indices'] if readable else (deduced or {}).get(p['side'], ([], None))[0]
        hand = tuple((deck[i] for i in hand_slots if deck and 0 <= i < len(deck)))
        cycle = tuple((deck[i] for i in p.get('cycle_deck_indices') or [] if deck and 0 <= i < len(deck)))
        nxt = None
        if readable and deck and (0 <= p.get('next_deck_index', -1) < len(deck)):
            nxt = deck[p['next_deck_index']]
        common = {'owner': p['side'], 'crowns': crowns[p['side']], 'tower_ids': tuple(tower_ids[p['side']]), 'revealed_cards': public_cards(revealed.get(p['side'], ()))}
        if readable:
            slot_by_card = {str(deck[i]): pos for pos, i in enumerate(hand_slots) if deck and 0 <= i < len(deck)}
            runtime_by_slot = {str(pos): {'form_code': int((hand_forms or {}).get(deck[i], 0))} for pos, i in enumerate(hand_slots) if deck and 0 <= i < len(deck)}
            abilities, evolutions = own_runtime_states(p, entities, side, tick, battle, evo_required)
            players.append(PlayerStateV1(elixir_exact=own_elixir, hand=hand, next_card=nxt, deck=tuple(deck), cycle=cycle, private_state_visible=True, metadata={'hand_slot_by_card': slot_by_card, 'hand_runtime_by_slot': runtime_by_slot}, ability_runtime_states=abilities, evolution_runtime_states=evolutions, runtime_provenance=_state_provenance(PLAYER_RUNTIME_SEMANTIC_FIELDS, {**({'ability_runtime_states': (SemanticEvidenceLevel.NATIVE_DERIVED, ('player+0x3a0/+0x3a8 controllers',))} if abilities else {}), **({'evolution_runtime_states': (SemanticEvidenceLevel.NATIVE_DERIVED, ('player+0x2e8 progress vector',))} if evolutions else {})}, tick, ()), **common))
            own_abilities = abilities
        else:
            players.append(PlayerStateV1(private_state_visible=False, **common))
    own_pending, own_pending_slots, own_pending_buildings = pending_actions(pending, side, tick)
    observation = ObservationV1(tier=ObservationTier.FAIR, tick=tick, owner=side, time=TimeStateV1(elapsed_ms=tick * TICK_MS, remaining_ms=remaining, server_time_ms=int(frame['game_tick']) * TICK_MS, elixir_multiplier=multiplier, tick_ms=TICK_MS), phase=phase, players=tuple(players), towers=tuple(towers), entities=tuple(entities), events=play_events(plays, tick, decks, battle), action_mask=action_mask(frame, side, own_elixir, reserved, towers, hand_forms, own_abilities, pending_ability_sources, lead_ticks=elixir_lead_ticks, tick=tick, touch_window=touch_window, pending_slots=own_pending_slots, pending_buildings=own_pending_buildings), pending_actions=own_pending, episode_id=episode_id, ruleset_id=ruleset_id())
    return (observation, battle)
