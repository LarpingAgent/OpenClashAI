from __future__ import annotations
import hashlib
COMMAND_AGE_TICKS = 21
REPLAY_TICK_AFTER_ISSUE = COMMAND_AGE_TICKS - 1
DECISION_TICKS = 5
FIRST_DECISION_TICK = 90
OWN_OVERHEAD_TICKS = {3: 65, 4: 153, 5: 267, 6: 51, 7: 128}
OPPONENT_LEAD_TICKS = {2: 1, 4: 1, 5: 2, 7: 1, 8: 8, 9: 42, 10: 104, 11: 182, 12: 92, 13: 109, 14: 85, 15: 113, 16: 78, 17: 88, 18: 57, 19: 26, 20: 4, 21: 1}

def _draw(distribution: dict[int, int], *key: object) -> int:
    digest = hashlib.sha256('|'.join(map(str, key)).encode()).digest()
    point = int.from_bytes(digest[:8], 'big') % sum(distribution.values())
    for value, count in sorted(distribution.items()):
        if point < count:
            return value
        point -= count
    raise AssertionError('unreachable')

def command_delay(replay_tag: str, owner: int) -> int:
    return REPLAY_TICK_AFTER_ISSUE + _draw(OWN_OVERHEAD_TICKS, 'overhead', replay_tag, owner)

def command_delay_in(replay_tag: str, owner: int, low: int, high: int) -> int:
    return _draw({value: 1 for value in range(int(low), int(high) + 1)}, 'delay-range', replay_tag, owner)

def elixir_lead(delay: int) -> int:
    return delay - REPLAY_TICK_AFTER_ISSUE + DECISION_TICKS - 1 if delay >= REPLAY_TICK_AFTER_ISSUE else 0

def live_delay(overheads: list[int], window: int=9, low: int=20, high: int=32) -> int:
    recent = list(overheads[-window:])
    recent += [5] * max(0, 3 - len(recent))
    recent.sort()
    middle = len(recent) // 2
    overhead = recent[middle] if len(recent) % 2 else (recent[middle - 1] + recent[middle]) / 2
    return int(min(high, max(low, round(REPLAY_TICK_AFTER_ISSUE + overhead))))

def opponent_lead(replay_tag: str, source_index: int) -> int:
    return _draw(OPPONENT_LEAD_TICKS, 'lead', replay_tag, source_index)

def opponent_seen_tick(replay_tag: str, source_index: int, lands: int) -> int:
    return lands + 1 - opponent_lead(replay_tag, source_index)
