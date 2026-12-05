from __future__ import annotations
import json
import time
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
BOOK = Path(__file__).with_name('clutch_handbook.json')
LOG = ROOT / 'build' / 'clutch_test.jsonl'
HOG, ICE_GOLEM, SKELETONS, ICE_SPIRIT = (26000021, 26000038, 26000010, 26000030)
CLUTCHES = {'Ice Golem + Skeletons': ({ICE_GOLEM, SKELETONS}, 3), 'Skeletons + Ice Spirit': ({SKELETONS, ICE_SPIRIT}, 2)}
TOWERS = {0: (5000000, 5000001, 5000002), 1: (5000003, 5000004, 5000005)}

def turned(owner: int, x: int, y: int) -> tuple[int, int]:
    return (int(x), int(y)) if owner == 0 else (18000 - int(x), 32000 - int(y))

class ClutchRunner:
    clashai_inputs = False
    has_extras = False
    deal_rule = False
    api_deck_state = 'n/a'
    opponent_source = 'not tracked (clutch test)'
    target_delay = 26
    decision_ticks = 5
    first_decision_tick = 90
    update = 'handbook'
    sample, elixir_lead = (False, 0)
    unknown_cards: list = []
    session = None

    def __init__(self, model: str='test:clutch'):
        self.model_name = model
        self.book = json.loads(BOOK.read_text())
        self.messages: list[str] = []
        self.opponent_seen: set[int] = set()
        self.side = 0
        self.frame, self.plays, self.queue = (None, [], [])
        self.handled: set = set()
        self.planned: list[dict] = []
        self.active: list[dict] = []
        self.alternate = 0

    def set_action_temperature(self, temperature) -> None:
        pass

    def start_battle(self, our_deck, opponent_deck, actor_owner: int, observation=None, initial_elixir=None, **_):
        self.side = int(actor_owner)
        self.handled, self.planned, self.active, self.opponent_seen = (set(), [], [], set())
        book = self.book.get(str(self.side)) or {}
        self.messages.append(f'clutch test: we are owner {self.side}; handbook for owner {self.side}: {sum((len(v) - 1 for v in book.values()))} clutches on {len(book)} Hog tiles')

    def end_battle(self) -> None:
        for a in self.active:
            self._finish(a, 'battle ended')
        self.active = []

    def warm_up(self) -> float:
        return 0.0

    def turn_tick(self, tick: int) -> int:
        return int(tick) - int(tick) % self.decision_ticks

    def observe(self, observation) -> None:
        pass

    def register_plays(self, plays, revealed=None):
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

    def _log(self, row: dict) -> None:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open('a') as handle:
            handle.write(json.dumps({'time': time.strftime('%Y-%m-%d %H:%M:%S'), **row}) + '\n')

    def _tower_hp(self) -> int:
        return sum((int(e.get('hp') or 0) for e in self.frame.get('entities') or () if int(e.get('category') or 0) in TOWERS[self.side]))

    def _finish(self, a: dict, how: str) -> None:
        ours = [{'card': int(p['card_id']), 'tick': int(p['tick']), 'x': p.get('x'), 'y': p.get('y')} for p in self.plays if int(p.get('side', -1)) == self.side and p.get('kind', 'card') == 'card' and (int(p['tick']) >= a['hog_lands'] - 30)]
        row = {**{k: a[k] for k in ('owner', 'tile', 'placement', 'clutch', 'hog_lands', 'planned')}, 'result': how, 'hog_gone': a.get('gone'), 'damage': a['hp_start'] - self._tower_hp(), 'our_plays': ours}
        row['perfect'] = how == 'hog dead' and row['damage'] == 0
        self._log(row)
        self.messages.append(f"clutch {a['clutch']} on Hog tile {a['tile']}: {how}, damage {row['damage']}{(' -- PERFECT' if row['perfect'] else '')}")

    def decide(self, observation):
        frame = self.frame
        tick = int(frame['game_tick'])
        me = next((p for p in frame['players'] if p['side'] == self.side))
        deck = me['deck_card_ids']
        hand = {deck[i] for i in me['hand_deck_indices'] if 0 <= i < len(deck)}
        for a in list(self.active):
            alive = any((int(e.get('card_id') or 0) == HOG and int(e.get('side', -1)) != self.side for e in frame.get('entities') or ()))
            if alive:
                a['seen'] = True
            elif a.get('seen') or tick > a['hog_lands'] + 40:
                a['gone'] = tick
                self._finish(a, 'hog dead')
                self.active.remove(a)
        for q in self.queue:
            if int(q.get('side', -1)) == self.side or int(q.get('card_id') or 0) != HOG or q.get('x') is None:
                continue
            lands = tick + int(q['remaining_ticks'])
            key = (lands // 3, q['x'], q['y'])
            if key in self.handled:
                continue
            self.handled.add(key)
            fx, fy = turned(self.side, q['x'], q['y'])
            tile = [fx // 1000 + 0.5, fy // 1000 + 0.5]
            book = self.book.get(str(self.side)) or {}
            place = next((p for p, v in book.items() if [v['hog'][0] // 1000 + 0.5, v['hog'][1] // 1000 + 0.5] == tile), None)
            base = {'owner': self.side, 'tile': tile, 'placement': place, 'hog_lands': lands}
            if place is None:
                self._log({**base, 'result': 'skipped: Hog tile not in the handbook'})
                self.messages.append(f'Hog at tile {tile}: not a handbook tile, skipped')
                continue
            ready = [n for n, (cards, cost) in CLUTCHES.items() if cards <= hand and n in book[place] and (me['elixir_raw'] / 10000.0 >= cost)]
            if not ready:
                self._log({**base, 'result': 'skipped: no clutch in hand with the elixir', 'hand': sorted(hand), 'elixir': me['elixir_raw'] / 10000.0})
                self.messages.append(f'Hog at tile {tile}: no clutch in hand, skipped')
                continue
            name = ready[self.alternate % len(ready)]
            self.alternate += 1
            plan = []
            for card, x, y, delay in book[place][name]['plays']:
                nx, ny = turned(self.side, x, y)
                land = lands + int(delay)
                plan.append({'card': int(card), 'column': nx // 1000, 'row': ny // 1000, 'lands': land, 'moment': land - self.target_delay - 1})
            late = [p for p in plan if p['moment'] < tick]
            a = {**base, 'clutch': name, 'planned': [{k: p[k] for k in ('card', 'column', 'row', 'lands')} for p in plan], 'hp_start': self._tower_hp()}
            if late:
                self._log({**a, 'result': f"skipped: the Hog was seen too late ({tick - min((p['moment'] for p in late))} ticks)"})
                continue
            self.planned += plan
            self.active.append(a)
            self.messages.append(f'Hog at tile {tile} lands at {lands}: {name} planned')
        moves = []
        for p in [p for p in self.planned if p['moment'] < tick + self.decision_ticks]:
            self.planned.remove(p)
            offset = max(0, min(4, p['moment'] - tick))
            moves.append(('play_card', None, p['card'], [p['column'], p['row']], offset))
        return moves
