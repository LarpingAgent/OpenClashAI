from __future__ import annotations
import copy
import numpy as np
TOWER_IDS = range(5000000, 5000010)
KING_SPOT = {0: (9000, 3000), 1: (9000, 29000)}
KING_ID = {0: 5000000, 1: 5000003}
HOLD_TICKS = 140

def is_two_v_two(frame: dict | None) -> bool:
    return bool(frame) and int(frame.get('player_count') or len(frame.get('players') or ())) == 4

def side_of(side, me: int):
    if side is None or int(side) < 0:
        return side
    side, me = (int(side), int(me))
    if side == me:
        return me & 1
    if side & 1 == me & 1:
        return None
    return 1 - (me & 1)

def team_of(side: int) -> int:
    return int(side) & 1

def visible_seats(frame: dict) -> list[int]:
    out = []
    for p in frame.get('players') or ():
        if p.get('readable') is False:
            continue
        hand, nxt = (p.get('hand_deck_indices') or [], p.get('next_deck_index'))
        if len(hand) == 4 and all((type(v) is int and -1 <= v < 8 for v in hand)):
            shown = [v for v in hand if v >= 0]
            if shown and len(set(shown)) == len(shown) and (type(nxt) is int) and (0 <= nxt < 8):
                out.append(int(p['side']))
    return sorted(out)

def seat_from_accounts(frame: dict, ours) -> int | None:
    hits = [int(p['side']) for p in frame.get('players') or () if tuple((int(v) for v in (p.get('account') or (0, 0))[:2])) in ours]
    return hits[0] if len(hits) == 1 else None

def _merge_counts(rows):
    out, index = ([], {})
    for row in rows:
        for card, count in row.get('card_counts') or ():
            if card in index:
                out[index[card]][1] += count
            else:
                index[card] = len(out)
                out.append([card, count])
    return out

def _opponent_row(rows: list[dict], side: int) -> dict:
    rows = sorted(rows, key=lambda r: int(r['side']))
    readable = [r for r in rows if r.get('readable') is not False] or rows
    merged = copy.deepcopy(readable[0])
    merged['side'] = side
    merged['elixir_raw'] = max((int(r.get('elixir_raw') or 0) for r in rows))
    for key in ('cards_played', 'elixir_spent', 'elixir_wasted'):
        if all((key in r for r in rows)):
            merged[key] = sum((int(r[key]) for r in rows))
    merged['card_counts'] = _merge_counts(rows)
    merged['abilities'] = [c for r in rows for c in r.get('abilities') or ()]
    merged['merged_from'] = [int(r['side']) for r in rows]
    merged.pop('readable', None)
    return merged

def _address(value) -> int:
    return int(value, 16) if isinstance(value, str) else int(value or 0)

def _towers(entities: list[dict], players: dict[int, dict]):
    king_addr = {_address(p.get('address')): s for s, p in players.items() if _address(p.get('address'))}
    halves = {0: [], 1: []}
    princesses, out, retarget, dropped = ([], [], {}, set())
    for e in entities:
        if e.get('card_id') != -1 or int(e.get('category') or 0) not in TOWER_IDS:
            continue
        if _address(e.get('address')) in king_addr:
            halves[team_of(king_addr[_address(e.get('address'))])].append(e)
        elif int(e.get('hp', -1)) < 0:
            dropped.add(e['address'])
        else:
            princesses.append(e)
    for team, parts in halves.items():
        if not parts:
            continue
        keep = min(parts, key=lambda e: int(e.get('hp', 0)))
        king = dict(keep)
        king['category'] = KING_ID[team]
        king['x'], king['y'] = KING_SPOT[team]
        king['hp'] = min((int(e.get('hp', 0)) for e in parts))
        king['max_hp'] = max((int(e.get('max_hp', 0)) for e in parts))
        king['kind'] = 13 if any((int(e.get('kind') or 0) == 13 for e in parts)) else keep.get('kind')
        king['side'] = team
        king['two_v_two_halves'] = [[e['category'], e['side'], e['x'], e.get('hp')] for e in parts]
        out.append(king)
        for e in parts:
            if e is not keep:
                retarget[e['address']] = keep['address']
                dropped.add(e['address'])
    for e in princesses:
        p = dict(e)
        team = team_of(e['side'])
        p['category'] = KING_ID[team] + (1 if int(e['x']) < 9000 else 2)
        p['side'] = team
        out.append(p)
    return (out, retarget, dropped)

def settle(frame: dict, me: int) -> dict:
    if not is_two_v_two(frame):
        return frame
    me = int(me)
    team = me & 1
    rows = {int(p['side']): p for p in frame.get('players') or ()}
    if me not in rows or rows[me].get('readable') is False:
        raise ValueError(f'2v2: my seat {me} did not read')
    opponents = [s for s in rows if s & 1 != team]
    out = {k: v for k, v in frame.items() if k not in ('players', 'entities', 'queue')}
    mine = copy.deepcopy(rows[me])
    mine['side'] = team
    mine.pop('readable', None)
    out['players'] = sorted([mine, _opponent_row([rows[s] for s in opponents], 1 - team)], key=lambda r: r['side'])
    towers, retarget, dropped = _towers(frame.get('entities') or (), rows)
    tower_addresses = {e['address'] for e in frame.get('entities') or () if e.get('card_id') == -1 and int(e.get('category') or 0) in TOWER_IDS}
    entities = []
    for e in frame.get('entities') or ():
        if e['address'] in tower_addresses:
            continue
        u = dict(e)
        u['side'] = team_of(e['side'])
        if u.get('target') in retarget:
            u['target'] = retarget[u['target']]
        us = u.get('us')
        if isinstance(us, dict) and us.get('buffs'):
            us = dict(us)
            us['buffs'] = [list(b[:3]) + [team_of(b[3]) if int(b[3]) >= 0 else b[3]] + list(b[4:]) for b in us['buffs']]
            u['us'] = us
        entities.append(u)
    for t in towers:
        if t.get('target') in retarget:
            t['target'] = retarget[t['target']]
    out['entities'] = sorted(towers, key=lambda e: e['category']) + entities
    out['decoded_entity_count'] = len(out['entities'])
    queue = []
    for q in frame.get('queue') or ():
        side = side_of(q.get('side', -1), me)
        if side is None:
            continue
        queue.append({**q, 'side': side})
    out['queue'] = queue
    out['player_count'] = 2
    out['two_v_two'] = {'me': me, 'teammate': me ^ 2, 'opponents': sorted(opponents), 'team': team, 'dropped_objects': len(dropped), 'unreadable': sorted((s for s, r in rows.items() if r.get('readable') is False))}
    return out

def accounts_for(accounts, me: int) -> list[dict]:
    out = []
    for a in accounts or ():
        if not a:
            continue
        side = side_of(a.get('side'), me)
        if side is not None:
            out.append({**a, 'side': side, 'seat': int(a['side'])})
    return out

def plays_for(plays, me: int) -> list[dict]:
    out = []
    for p in plays or ():
        side = side_of(p.get('side'), me)
        if side is not None:
            out.append({**p, 'side': side, 'seat': p.get('side')})
    return out

def revealed_for(revealed, me: int):
    if not revealed or len(revealed) != 4:
        return revealed
    team = int(me) & 1
    mine = list(revealed[int(me)] or ())
    theirs = []
    for s in (s for s in range(4) if s & 1 != team):
        theirs += [c for c in revealed[s] or () if c not in theirs]
    return [mine, theirs] if team == 0 else [theirs, mine]
KING_1V1 = np.zeros((32, 18), bool)
KING_1V1[1:5, 7:11] = KING_1V1[27:31, 7:11] = True
KING_2V2 = np.zeros((32, 18), bool)
KING_2V2[1:5, 5:13] = KING_2V2[27:31, 5:13] = True
EXTRA_2V2 = KING_2V2 & ~KING_1V1

def legal_2v2(legal):

    def wrapped(card, owner, lanes, last):
        mask = np.asarray(legal(card, owner, lanes, last), bool)
        if mask.shape == KING_1V1.shape and (not (mask & KING_1V1).any()):
            mask = mask & ~EXTRA_2V2
        return mask
    return wrapped
