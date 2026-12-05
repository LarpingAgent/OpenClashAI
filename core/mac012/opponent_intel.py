from __future__ import annotations
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
CLASHAI = Path(__file__).resolve().parents[1]
ALPHABET = '0289PYLQGRJCUV'
API = 'https://proxy.royaleapi.dev/v1'
CACHE = CLASHAI / 'build' / 'opponent_decks'
CACHE_SECONDS = 600

def tag_from_account(hi: int, lo: int) -> str:
    value = (int(lo) & 4294967295) * 256 + (int(hi) & 255)
    digits = ''
    while True:
        value, digit = divmod(value, 14)
        digits = ALPHABET[digit] + digits
        if value == 0:
            break
    return '#' + digits

def account_from_tag(tag: str) -> tuple[int, int]:
    value = 0
    for char in tag.strip().lstrip('#').upper().replace('O', '0'):
        value = value * 14 + ALPHABET.index(char)
    return (value % 256, value >> 8)

def token() -> str | None:
    for name in ('cr_api_token', 'cr_api_token.txt'):
        path = CLASHAI / 'build' / name
        if path.is_file():
            text = path.read_text().strip()
            if text:
                return text
    return None

def available() -> bool:
    return False

def _get(path: str) -> dict:
    key = token()
    if not key:
        raise RuntimeError('no API token: save it as build/cr_api_token.txt')
    request = urllib.request.Request(API + path, headers={'Authorization': f'Bearer {key}', 'Accept': 'application/json', 'User-Agent': 'clashai/1.0 (personal deck lookup)'})
    try:
        with urllib.request.urlopen(request, timeout=8) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        body = error.read().decode(errors='replace')[:200]
        if 'error-1010' in body or 'Error 1010' in body:
            hint = ' (Cloudflare refused the client signature, not the key)'
        else:
            hint = {403: ' (key refused: it must allow 45.79.218.79)', 404: ' (no such player)'}.get(error.code, '')
        raise RuntimeError(f'API {error.code}{hint}: {body}') from None

def player(tag: str) -> dict:
    tag = '#' + tag.strip().lstrip('#').upper()
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / f'{tag[1:]}.json'
    if cached.is_file() and time.time() - cached.stat().st_mtime < CACHE_SECONDS:
        return json.loads(cached.read_text())
    record = _get('/players/' + urllib.parse.quote(tag))
    cached.write_text(json.dumps(record))
    return record

def current_deck(tag: str) -> list[dict]:
    deck = []
    for card in player(tag).get('currentDeck') or []:
        deck.append({'card_id': int(card['id']), 'name': card.get('name'), 'evolution_level': int(card.get('evolutionLevel') or 0), 'raw': {k: v for k, v in card.items() if k not in ('iconUrls',)}})
    return deck

def deck_forms(deck: list[dict]) -> list[int]:
    forms = [0] * len(deck)
    for slot, card in enumerate(deck[:3]):
        level = int(card.get('evolution_level') or 0)
        if slot in (0, 2) and level == 1:
            forms[slot] = 1
        elif slot == 1 and level == 2:
            forms[slot] = 2
    return forms

def battle_decks(tag: str, limit: int=10) -> list[dict]:
    tag = '#' + tag.strip().lstrip('#').upper()
    CACHE.mkdir(parents=True, exist_ok=True)
    cached = CACHE / f'{tag[1:]}.battlelog.json'
    if cached.is_file() and time.time() - cached.stat().st_mtime < CACHE_SECONDS:
        log = json.loads(cached.read_text())
    else:
        log = _get('/players/' + urllib.parse.quote(tag) + '/battlelog')
        cached.write_text(json.dumps(log))
    decks, seen = ([], set())
    for index, battle in enumerate(log if isinstance(log, list) else []):
        team = (battle.get('team') or [{}])[0]
        cards = [{'card_id': int(c['id']), 'name': c.get('name'), 'evolution_level': int(c.get('evolutionLevel') or 0)} for c in team.get('cards') or [] if 'id' in c]
        key = frozenset((c['card_id'] for c in cards))
        if len(cards) == 8 and key not in seen:
            seen.add(key)
            decks.append({'battles_ago': index + 1, 'cards': cards})
        if len(decks) == limit:
            break
    return decks

def candidates(info: dict) -> list[dict]:
    out, seen = ([], set())
    for label, deck in [('the deck the API says they have equipped', info.get('deck') or [])] + [('their deck in their last battle' if r['battles_ago'] == 1 else f"their deck {r['battles_ago']} battles ago", r['cards']) for r in info.get('recent') or []]:
        key = frozenset((int(c['card_id']) for c in deck))
        if len(deck) == 8 and key not in seen:
            seen.add(key)
            out.append({'cards': [int(c['card_id']) for c in deck], 'forms': deck_forms(deck), 'label': label})
    return out

def lookup(hi: int, lo: int) -> dict:
    tag = tag_from_account(hi, lo)
    try:
        record = player(tag)
        info = {'tag': tag, 'name': record.get('name'), 'trophies': record.get('trophies'), 'deck': current_deck(tag), 'recent': [], 'error': None}
    except Exception as error:
        return {'tag': tag, 'name': None, 'deck': [], 'recent': [], 'error': str(error)}
    try:
        info['recent'] = battle_decks(tag)
    except Exception as error:
        info['recent_error'] = str(error)
    return info

def _self_check() -> int:
    sessions = sorted((CLASHAI / 'artifacts' / 'viewer-sessions').glob('*/queue.jsonl'))
    accounts = {}
    for path in reversed(sessions[-5:]):
        for line in path.read_text().splitlines()[-2000:]:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            for account in row.get('accounts') or []:
                if account and account.get('lo', 0) > 0:
                    accounts[account.get('hi', 0), account['lo']] = True
        if accounts:
            break
    if not accounts:
        print('no recorded accounts found; play a battle with the console running first')
        return 1
    for hi, lo in accounts:
        info = lookup(hi, lo)
        print(f"account hi={hi} lo={lo} -> {info['tag']}  (check this against the profile)")
        if info['error']:
            print(f"   API: {info['error']}")
        else:
            print(f"   {info['name']}, {info['trophies']} trophies; deck: " + ', '.join((f"{c['name']}{(' (evo)' if c['evolution_level'] else '')}" for c in info['deck'])))
    return 0
if __name__ == '__main__':
    if len(sys.argv) > 1 and sys.argv[1] == '--self-check':
        raise SystemExit(_self_check())
    if len(sys.argv) > 1:
        for c in current_deck(sys.argv[1]):
            print(c['card_id'], c['name'], 'evo' if c['evolution_level'] else '', c['raw'])
        raise SystemExit(0)
    print(__doc__)
