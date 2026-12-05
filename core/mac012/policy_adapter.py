from __future__ import annotations
import importlib.util
import json
import sys
import time
from pathlib import Path
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REF = ROOT / 'ref-policy-il'
RUNS = ROOT / 'runs' / 'policy'
DECISION_TICKS = 5
FIRST_DECISION_TICK = 90
TOWER_SPOTS = ((9000, 3000, 0, True), (3500, 6500, 0, False), (14500, 6500, 0, False), (9000, 29000, 1, True), (3500, 25500, 1, False), (14500, 25500, 1, False))
_policy = None

def policy():
    global _policy
    if _policy is None:
        if 'native_engine' not in sys.modules:
            if not (REF / '__init__.py').is_file():
                raise RuntimeError(f"no clone of Policy's repo at {REF} (git clone the engine repository ref-policy)")
            spec = importlib.util.spec_from_file_location('native_engine', REF / '__init__.py', submodule_search_locations=[str(REF)])
            module = importlib.util.module_from_spec(spec)
            sys.modules['native_engine'] = module
            spec.loader.exec_module(module)
        import native_engine.engine as engine
        import native_engine.il.data as data
        import native_engine.il.model as model
        _policy = type('Policy', (), {'engine': engine, 'data': data, 'model': model})
    return _policy

def is_policy(name: str | None) -> bool:
    return bool(name) and str(name).startswith('policy:')

def available() -> list[str]:
    import model_server as MS
    return ([f'policy:{path.stem}' for path in sorted(RUNS.glob('*.pt'))] if RUNS.is_dir() else []) + MS.remote_models()

def latest() -> str | None:
    files = sorted(RUNS.glob('*.pt'), key=lambda path: path.stat().st_mtime) if RUNS.is_dir() else []
    if files:
        return f'policy:{files[-1].stem}'
    import model_server as MS
    remote = MS.remote_models()
    return remote[0] if remote else None

def checkpoint(name: str) -> Path:
    return RUNS / f"{str(name).split(':', 1)[1]}.pt"

def runner(name: str):
    import model_server as MS
    if str(name).endswith(MS.REMOTE):
        if (Path(__file__).resolve().parents[1] / 'play-only').exists():
            import remote_play
            try:
                import local_play
                free = local_play.free_runner(MS, name)
            except Exception:
                free = None
            if free is not None:
                return free
            return remote_play.RemotePlayRunner(name)
        import policy_v2
        return policy_v2.PolicyV2Runner(name, None)
    import policy_flat
    import policy_v2
    path = checkpoint(name)
    if policy_v2.is_v2(path):
        return policy_v2.PolicyV2Runner(name, path)
    if policy_flat.is_flat(path):
        return policy_flat.PolicyFlatRunner(name, path)
    return PolicyRunner(name)

def _ms(value):
    if value is None:
        return None
    value = int(value)
    return None if value < 0 or value > 3600000 else (value + 49) // 50 * 50

def _catalog() -> dict[int, dict]:
    data = json.loads((ROOT / 'live_card_catalog.json').read_text())
    return {int(row['card_id']): row for row in data.get('cards', [])}

class StateBuilder:

    def __init__(self, live=None):
        self.live = live
        self.ids: dict[int, tuple[int, int]] = {}
        self.next_id = 1
        self.tower_seen: set[int] = set()
        self.towers_down: set[int] = set()
        self.given: set = set()
        self.sequence = 0
        self.costs = {card: row.get('elixir') for card, row in _catalog().items()}

    def _number(self, address, card: int) -> int:
        key = int(str(address), 16) if isinstance(address, str) else int(address or 0)
        known = self.ids.get(key)
        if known is None or known[1] != card:
            known = self.ids[key] = (self.next_id, card)
            self.next_id += 1
        return known[0]

    def _crowns(self, entities: list[dict]) -> tuple[int, int]:
        towers = {(e['x'], e['y']): e for e in entities if e.get('card_id') == -1 and e.get('kind', 12) != 0}
        crowns = [0, 0]
        for index, (x, y, owner, king) in enumerate(TOWER_SPOTS):
            found = towers.get((x, y))
            if found is not None and int(found.get('hp', 0)) > 0:
                self.tower_seen.add(index)
            elif index in self.tower_seen and (found is None or int(found.get('hp', 0)) == 0):
                self.towers_down.add(index)
        for index in self.towers_down:
            owner, king = (TOWER_SPOTS[index][2], TOWER_SPOTS[index][3])
            crowns[1 - owner] = 3 if king else min(3, crowns[1 - owner] + 1)
        return (crowns[0], crowns[1])

    def entity(self, e: dict, unit_state: dict | None=None):
        J = policy()
        extra = {}
        if unit_state is not None:
            import native_engine.clashai as clashai
            extra['states'] = clashai.unit_state_tuple(unit_state)
        card = int(e.get('card_id', -1))
        number = self._number(e.get('address'), card)
        if e.get('kind') == 0:
            kind = 'projectile' if (int(e.get('data_id') or 0) & 4294967295) // 1000000 == 10 else 'area'
            return J.engine.Entity(number, int(e['side']), card, int(e['x']), int(e['y']), None, None, None, None, kind, None, **extra)
        attack = bool(e.get('has_attack'))
        target = e.get('target')
        has_target = attack and target not in (None, 0, '0x0', '0')
        hp, max_hp = (int(e.get('hp', -1)), int(e.get('max_hp', -1)))
        return J.engine.Entity(number, int(e['side']), card, int(e['x']), int(e['y']), None if hp < 0 else hp, None if max_hp < 0 else max_hp, 0 if has_target else None, _ms(e.get('atk_load', 0)) if attack else None, 'building' if card == -1 else 'troop', _ms(e.get('deploy_remaining')), **extra)

    def player(self, row: dict | None, owner: int):
        J = policy()
        if not row:
            return J.engine.Player(owner, 0, (), ())
        deck = [int(c) for c in row.get('deck_card_ids') or []]
        hand = []
        for slot, index in enumerate(row.get('hand_deck_indices') or []):
            if isinstance(index, int) and 0 <= index < len(deck):
                card = deck[index]
                cost = self.costs.get(card)
                hand.append(J.engine.HandCard(slot, card, -1 if cost is None else int(cost), 0, card))
        cycle = tuple((deck[i] for i in row.get('cycle_deck_indices') or [] if isinstance(i, int) and 0 <= i < len(deck)))
        return J.engine.Player(owner, int(row.get('elixir_raw') or 0), tuple(hand), cycle)

    def state(self, frame: dict, plays: list[dict]):
        J = policy()
        tick = int(frame['game_tick'])
        rows = {int(p['side']): p for p in frame.get('players') or ()}
        entities = list(frame.get('entities') or ())
        states = self.live.rows(frame) if self.live is not None else {}
        new = []
        for p in sorted(plays, key=lambda p: (int(p['tick']), p.get('seq') or 0)):
            key = (int(p['tick']), int(p['side']), int(p['card_id']), p.get('seq'))
            if p.get('kind', 'card') != 'card' or int(p['side']) not in (0, 1) or int(p['tick']) > tick or (key in self.given):
                continue
            self.given.add(key)
            self.sequence += 1
            cost = self.costs.get(int(p['card_id']))
            new.append(J.engine.CardPlay(self.sequence, int(p['tick']), int(p['side']), int(p['card_id']), -1 if cost is None else int(cost)))
        return J.engine.State(0, tick, False, None, self._crowns(entities), tuple((self.player(rows.get(o), o) for o in (0, 1))), tuple((self.entity(e, states.get(e.get('address'))) for e in entities)), tuple(new), self.sequence + 1)

class PolicyRunner:
    clashai_inputs = False
    has_extras = False
    deal_rule = False
    api_deck_state = 'n/a'
    opponent_source = 'not tracked (his model sees the cards they play)'
    target_delay = 22
    HOLD_LIMIT = 22 + 60

    def __init__(self, model: str, device: str='cpu'):
        self.card_temperature = None
        import torch
        J = policy()
        torch.set_num_threads(2)
        path = checkpoint(model)
        saved = torch.load(path, map_location=device, weights_only=True)
        self.policy = J.model.Policy(**saved['config']).to(device).eval()
        self.policy.load_state_dict(saved['model'])
        self.vocab = {int(k): int(v) for k, v in saved['vocab'].items()}
        self.update = saved.get('update')
        weight = saved['model'].get('unit_state.weight')
        self.unit_states = weight is not None and bool(weight.abs().sum() > 0)
        self.model_name, self.device = (model, device)
        self.decision_ticks, self.first_decision_tick = (DECISION_TICKS, FIRST_DECISION_TICK)
        self.sample, self.elixir_lead = (True, 0)
        self.messages: list[str] = []
        self.opponent_seen: set[int] = set()
        self.agent = None
        self.builder = None
        self.frame, self.plays = (None, [])
        self.pending: dict | None = None
        self.held = False
        self.side = 0
        self.unknown_cards = sorted((c for c, row in _catalog().items() if c not in self.vocab and 26000000 <= c < 29000000 and row.get('standard_1v1') and (not row.get('not_in_use'))))

    def set_action_temperature(self, temperature) -> None:
        self.card_temperature = None if temperature is None else float(temperature)

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **_):
        J = policy()
        self.side = int(actor_owner)
        self.agent = J.model.Agent(self.policy, self.vocab, self.side, decode='policy', device=self.device)
        if self.unit_states:
            from live_unit_states import LiveUnitStates
            self.builder = StateBuilder(LiveUnitStates())
        else:
            self.builder = StateBuilder()
        self.pending, self.opponent_seen = (None, set())
        unseen = [c for c in our_deck or [] if int(c) not in self.vocab]
        if unseen:
            self.messages.append(f'{len(unseen)} of our cards are unknown to {self.model_name} (newer than its game build): {unseen}')

    def end_battle(self) -> None:
        self.agent = self.builder = None

    def warm_up(self) -> float:
        started = time.time()
        frame = {'game_tick': 90, 'players': [{'side': s, 'elixir_raw': 50000, 'deck_card_ids': list(range(26000000, 26000008)), 'hand_deck_indices': [0, 1, 2, 3], 'cycle_deck_indices': [4, 5, 6, 7]} for s in (0, 1)], 'entities': [{'address': hex(4096 + i), 'kind': 13, 'side': o, 'x': x, 'y': y, 'card_id': -1, 'hp': 3000, 'max_hp': 3000} for i, (x, y, o, _k) in enumerate(TOWER_SPOTS)]}
        self.start_battle(frame['players'][0]['deck_card_ids'], None, 0)
        self.see(frame, [])
        self.decide(None)
        self.end_battle()
        self.messages.clear()
        return (time.time() - started) * 1000.0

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

    def see(self, frame: dict, plays: list[dict], queue=None) -> None:
        self.frame, self.plays = (frame, plays)

    def decide(self, observation):
        import numpy as np
        import torch
        J = policy()
        state = self.builder.state(self.frame, self.plays)
        tick = state.tick
        if self.pending is not None:
            landed = any((p.owner == self.side and p.card == self.pending['card'] for p in state.plays))
            if landed or tick - self.pending['turn'] > self.HOLD_LIMIT:
                self.pending = None
        row = self.agent.observer.observe(state)[0]
        self.held = self.pending is not None
        if self.held:
            row['slot_ok'] = np.zeros_like(row['slot_ok'])
        x = {k: torch.as_tensor(row[k])[None, None].to(self.device) for k in J.model.INPUT_KEYS}
        with torch.no_grad():
            logits, _value, self.agent.lstm = self.policy(x, self.agent.lstm)
            from native_engine.il.rl import TEMPERATURE, distribution, sample
            t = TEMPERATURE if self.card_temperature is None else max(0.001, TEMPERATURE * self.card_temperature)
            action = int(sample(distribution(logits[0, 0].float()[None], temperature=t))[0])
        if action < 2:
            return []
        slot, cell = divmod(action - 2, J.data.CELLS)
        me = state.players[self.side]
        card = next((c.card for c in me.hand if c.slot == slot), None)
        if card is None:
            return []
        wx, wy = J.data.cell_center(cell, self.side)
        self.pending = {'turn': tick, 'card': card}
        return [('play_card', slot, card, [int(wx) // 1000, int(wy) // 1000], 0)]

def add(path: Path) -> str:
    import shutil
    import torch
    J = policy()
    saved = torch.load(path, map_location='cpu', weights_only=True)
    missing = [k for k in ('model', 'config', 'vocab') if k not in saved]
    if missing:
        raise SystemExit(f"{path} is not one of his checkpoints (no {', '.join(missing)})")
    policy = J.model.Policy(**saved['config'])
    policy.load_state_dict(saved['model'])
    update = saved.get('update')
    stem = f'u{update}' if update is not None else path.stem
    RUNS.mkdir(parents=True, exist_ok=True)
    target = RUNS / f'{stem}.pt'
    shutil.copy2(path, target)
    params = sum((p.numel() for p in policy.parameters()))
    print(f"added policy:{stem} ({params:,} parameters, PPO update {update}, config {saved['config']}) -> {target}")
    return f'policy:{stem}'
if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description="add a checkpoint of Policy's to the console")
    parser.add_argument('--add', type=Path, required=True, help='his .pt file (e.g. ~/Downloads/latest.pt)')
    add(parser.parse_args().add.expanduser())
