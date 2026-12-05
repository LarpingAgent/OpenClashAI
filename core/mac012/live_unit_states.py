from __future__ import annotations
import json
from pathlib import Path
TABLES = Path(__file__).resolve().parent / 'data' / 'unit_state_tables.json'
VARIABLES = Path(__file__).resolve().parent / 'data' / 'variables-160635001.json'
TAGS = Path(__file__).resolve().parent / 'data' / 'game_tags-160635001.json'
STATE_NAMES = {0: 'idle', 1: 'moving', 2: 'attacking', 3: 'dashing', 4: 'deploying', 5: 'river_jump', 6: 'underground', 7: 'ability_underground', 10: 'ability_cast', 11: 'waiting_to_appear', 12: 'pulled', 13: 'reeling_to_building', 14: 'hooking', 16: 'deflecting'}

class LiveUnitStates:

    def __init__(self, tables: Path=TABLES):
        data = json.loads(tables.read_text())
        self.effects = {int(k): v for k, v in data['effects'].items()}
        self.characters = {int(k): v for k, v in data['characters'].items()}
        self.names = {int(k): v for k, v in (data.get('names') or {}).items()}
        self.ability_buffs = set(data['abilityBuffs'])
        self.tag_names = json.loads(TAGS.read_text())['tags']
        self.variable_names = {int(k): v['name'] for k, v in json.loads(VARIABLES.read_text())['variables'].items()}
        self.last: dict = {}

    def reset(self) -> None:
        self.last = {}

    def rows(self, frame: dict) -> dict:
        tick = int(frame.get('game_tick') or 0)
        by_address = {}
        controllers = {}
        for player in frame.get('players') or ():
            for c in player.get('abilities') or ():
                for unit in c.get('units') or ():
                    if unit >= 0:
                        controllers[int(unit)] = c
        ids = {e['address']: int(e.get('category') or 0) for e in frame.get('entities') or ()}
        for e in frame.get('entities') or ():
            us = e.get('us')
            if us is None:
                continue
            oid = int(e.get('category') or 0)
            data_id = int(e.get('data_id') or 0) & 4294967295
            if e.get('kind') == 0 and 'aim' in us:
                row = {'nativeObjectId': oid, 'kind': 'projectile', 'name': self.names.get(data_id, ''), 'cardId': int(e.get('card_id', -1)), 'sourceObjectId': us['source'], 'x': e['x'], 'y': e['y'], 'z': us['z'], 'dx': us['dx'], 'dy': us['dy'], 'aimX': us['aim'][0], 'aimY': us['aim'][1], 'aimObjectId': us['aim_object'] if us['aim_object'] >= 0 else None, 'startX': us['start'][0], 'startY': us['start'][1]}
                if us.get('prj'):
                    row['prjRaw'] = [int(v) for v in us['prj']]
                if 'prj_units' in us:
                    row['prjUnits'] = [int(v) for v in us['prj_units']]
                    row['prjD8'] = int(us.get('prj_d8', -1))
                    row['prjSub'] = [[int(v) for v in r] for r in us['prj_sub']]
            elif e.get('kind') == 0:
                row = {'nativeObjectId': oid, 'kind': 'area', 'name': self.names.get(data_id, ''), 'remainingMs': us['area_ms'], 'durationMs': us['area_life']}
                if 'area_raw' in us:
                    row['areaRaw'] = [int(v) for v in us['area_raw']]
                    row['areaUnits'] = [int(v) for v in us['area_units']]
            if e.get('kind') == 0 and 'acts' in us:
                row.update(actions=[int(a) for a in us['acts']], schedule=[[int(a), int(t)] for a, t in us.get('sched') or []], actionState=[[int(a), [int(v) for v in vals]] for a, vals in us.get('astate') or []], contexts=[[int(k), int(v)] for k, v in us.get('ctx') or []], actionLists=[[int(a), [[int(x) for x in l] for l in ls]] for a, ls in us.get('alists') or []], actionHead=[[int(x) for x in h] for h in us.get('ahead') or []])
            if e.get('kind') == 0:
                pass
            elif int(e.get('hp', -1)) < 0:
                row = {'nativeObjectId': oid, 'kind': 'timed', 'name': self.characters.get(data_id, {}).get('name') or self.names.get(data_id, ''), 'fuseMs': int(e.get('deploy_remaining') or 0)}
            else:
                row = self._unit(e, us, oid, data_id, controllers, tick)
            by_address[e['address']] = row
        return by_address

    def _tags(self, pair) -> list | None:
        if pair is None:
            return None
        word = pair[0] & 4294967295 | (pair[1] & 4294967295) << 32
        return [self.tag_names[b] if b < len(self.tag_names) else f'#{b}' for b in range(64) if word >> b & 1]

    def _unit(self, e: dict, us: dict, oid: int, data_id: int, controllers: dict, tick: int) -> dict:
        state = int(e.get('behavior_state_raw') or 0)
        character = self.characters.get(data_id, {})
        buffs = []
        for effect_id, left, elapsed, side, speed, hit, source in us.get('buffs') or ():
            name = self.effects.get(effect_id & 4294967295, {}).get('name', str(effect_id))
            buffs.append({'name': name, 'globalId': effect_id & 4294967295, 'remainingMs': left, 'elapsedMs': elapsed, 'sourceOwner': side, 'sourceObjectId': source if source >= 0 else None, 'hitSpeedPercent': hit, 'speedPercent': speed, 'spawnSpeedPercent': self.effects.get(effect_id & 4294967295, {}).get('spawnSpeedPercent'), 'stopsMovement': speed <= -100, 'stopsAttacks': hit <= -100})
        row = {'nativeObjectId': oid, 'kind': 'unit', 'name': character.get('name', ''), 'state': state, 'leavesOnDeath': list(character.get('leavesOnDeath') or ()), 'stateName': STATE_NAMES.get(state), 'hidden': bool(us['hidden']), 'immune': bool(us['immune']), 'tags': self._tags(us.get('tags')), 'invisible': bool(us['invisible']), 'airborne': bool(us['airborne']), 'buffs': buffs, 'attack': None, 'charge': int(e['charge']) if e.get('has_move') else None, 'pushed': bool(us['pushed']), 'pushRemainingMs': int(us['push_ms']), 'shield': int(us['shield'][0]), 'shieldMax': int(us['shield'][1]), 'z': int(us.get('z', 0)), 'jumpRemainingMs': int(us.get('jump_ms', 0)), 'invisibleAgainMs': int(us.get('invisible_again_ms', 0)), 'surfaceAt': tuple(us['surface']) if state in (6, 7) and us.get('surface', [-1])[0] >= 0 else None}
        if 5000000 <= oid < 5000006 and 'King' in row['name']:
            row['kingAwake'] = int(e.get('kind') or 0) != 12
        elif row['name'] == 'DaggerDuchess' and us.get('daggers', -1) >= 0:
            row['daggers'] = int(us['daggers'])
        if row['name'] == 'Musketeer_EV1':
            ammo = (us.get('a10') or [-1, -1])[1]
            row['snipeAmmo'] = ammo if 0 <= ammo <= 3 else None
        if 'vars' in us:
            row['variables'] = {self.variable_names.get(k, f'#{k}'): v for k, v in us['vars']}
        if 'waypoint' in us and int(e.get('has_move') or 0):
            row['waypoint'] = tuple(us['waypoint'])
            row['facing'] = tuple(us['facing'])
        if 'bcomp' in us:
            row['buffRaw'] = [[int(x) for x in r] for r in us['braw']]
            row['buffs2'] = [[int(x) for x in r] for r in us['buffs2']]
            row['buffComp'] = [int(x) for x in us['bcomp']]
        if 'hlt' in us:
            row['hltRaw'] = [int(v) for v in us['hlt']]
            row['hitBy'] = [[int(x) for x in r] for r in us['hit_by']]
            row['hltLists'] = [[int(x) for x in r] for r in us['hl']]
        if 'links' in us:
            row['links'] = [[int(x) for x in r] for r in us['links']]
            row['unlinking'] = [[int(x) for x in r] for r in us.get('unlinking', [])]
        if us.get('atk'):
            row['atkRaw'] = [int(v) for v in us['atk']]
        if us.get('mov'):
            row['movRaw'] = [int(v) for v in us['mov']]
        if 'atk_lists' in us:
            row['atkLists'] = [[int(x) for x in l] for l in us['atk_lists']]
        if 'mov_lists' in us:
            row['movLists'] = [[int(x) for x in l] for l in us['mov_lists']]
        if us.get('ent'):
            row['entRaw'] = [int(v) for v in us['ent']]
        if us.get('king'):
            row['kingRaw'] = [int(v) for v in us['king']]
        if 'acts' in us:
            row['actions'] = [int(a) for a in us['acts']]
            row['schedule'] = [[int(a), int(t)] for a, t in us.get('sched') or []]
            row['actionState'] = [[int(a), [int(v) for v in vals]] for a, vals in us.get('astate') or []]
            row['contexts'] = [[int(k), int(v)] for k, v in us.get('ctx') or []]
            row['actionLists'] = [[int(a), [[int(x) for x in l] for l in ls]] for a, ls in us.get('alists') or []]
            row['actionHead'] = [[int(x) for x in h] for h in us.get('ahead') or []]
        if character.get('spawns') and us.get('spawn_ms', -1) >= 0:
            row['spawns'] = character['spawns']
            row['spawnTimerMs'] = us['spawn_ms']
        if e.get('has_attack') and character:
            hit_speed = int(character.get('hitSpeedMs') or 0)
            timeline = int(e.get('atk_timeline') or 0)
            row['attack'] = {'stage': int(e.get('atk_stage') or 0), 'timelineMs': timeline, 'loadMs': int(e.get('atk_load') or 0), 'hitCount': us['hit_count'], 'hitSpeedMs': hit_speed, 'loadTimeMs': character.get('loadTimeMs'), 'cycleMs': timeline % hit_speed if state == 2 and hit_speed > 0 else None, 'dashCooldownMs': us['dash_ms'], 'dashHop': us.get('hop', 0), 'specialCooldownMs': us.get('special_ms', 0), 'returnShot': {'elapsedMs': us['shot'][1], 'totalMs': us['shot'][2]} if us.get('shot', [0])[0] else None}
        controller = controllers.get(oid)
        if controller is not None:
            most = character.get('abilityMaxCharges')
            charges = int(controller.get('charges', -1))
            uses = most - charges if most and most > 0 and (charges >= 0) else None
            ability = {'controllerSlot': controller.get('controller_slot'), 'buttonState': controller.get('button'), 'remainingCooldownMs': controller.get('cooldown_ms'), 'configuredCooldownMs': controller.get('configured_ms'), 'remainingChargesRaw': charges, 'maxCharges': most, 'uses': uses, 'used': uses > 0 if uses is not None else bool(controller.get('used')), 'effectDelayMs': max(0, int(controller.get('effect_delay_ms') or 0))}
            own = [b for b in buffs if b['name'] in self.ability_buffs and b['sourceObjectId'] == oid]
            active = bool(own) or state in (7, 16) or (ability['used'] and state == 4) or (ability['used'] and state == 3 and (row['name'] == 'GoldenKnight'))
            ability['phase'] = 'casting' if state == 10 else 'active' if active else 'casting' if ability['effectDelayMs'] > 0 else None
            ability['phaseElapsedMs'] = own[0]['elapsedMs'] if own and ability['phase'] == 'active' else None
            ability['sinceUseMs'] = self._since(e['address'], ability, tick)
            row['ability'] = ability
        return row

    def _since(self, address, ability: dict, tick: int):
        count = ability['uses'] if ability['uses'] is not None else int(ability['used'])
        prev = self.last.get(address)
        if prev is None or count != prev[0]:
            if count == 0:
                at = None
            elif (ability['configuredCooldownMs'] or 0) > 0 and (ability['remainingCooldownMs'] or 0) > 0:
                at = tick - (ability['configuredCooldownMs'] - ability['remainingCooldownMs']) // 50 + 1
            else:
                at = tick if prev is not None else None
            self.last[address] = (count, at)
        at = self.last[address][1]
        return 50 * (tick - at) if at is not None else None
RARITY_FIRST_LEVEL = {'Common': 1, 'Rare': 3, 'Epic': 6, 'Legendary': 9, 'Champion': 11}
_RARITY = None

def deck_levels(player: dict) -> list:
    global _RARITY
    if _RARITY is None:
        import json
        from pathlib import Path
        _RARITY = json.loads((Path(__file__).resolve().parent / 'data' / 'card_rarity.json').read_text())
    out = []
    for card, index in zip(player.get('deck_card_ids') or (), player.get('deck_level_index') or ()):
        first = RARITY_FIRST_LEVEL.get(_RARITY.get(str(card)))
        out.append(first + index if first is not None and index >= 0 else None)
    return out
