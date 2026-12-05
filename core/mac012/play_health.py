from __future__ import annotations
REGULAR_TICKS = 3600

def hands_hidden(frame: dict) -> bool:
    players = frame.get('players') or []
    return len(players) >= 2 and all((list(p.get('hand_deck_indices') or []) == [-1, -1, -1, -1] and (not p.get('deck_card_ids')) for p in players))

def ours_in_battle(accounts, linked, tag) -> bool | None:
    rows = [a for a in accounts or [] if a and a.get('lo') is not None]
    if len(rows) < 2 or not linked:
        return None
    return any((tag(int(a.get('hi') or 0), int(a['lo'])) in linked for a in rows))

def no_play_cause(frame: dict, health: dict, clock_still_s: float, status: str='', ours: bool | None=None, unanswered_s: float=0.0) -> str:
    tick = int(frame.get('game_tick') or 0)
    state = str(health.get('status') or '')
    if state == 'terminal_or_unverified_towers' or (tick >= REGULAR_TICKS and clock_still_s > 3.0):
        return 'battle over'
    if clock_still_s > 3.0:
        return 'game clock stopped'
    if health.get('local_side') not in (0, 1):
        if hands_hidden(frame) and ours is False:
            return 'watching'
        if hands_hidden(frame) and ours is True:
            return 'no hand'
        return 'side unknown'
    if 'readonly' in state or 'readonly' in str(status):
        return 'read-only'
    if not health.get('can_control'):
        return f"not controllable: {state or '?'}"
    if unanswered_s > NO_ANSWER_S:
        return 'no answer'
    return 'nothing chosen'
NO_ANSWER_S = 3.0
LINES = {'watching': "Watching someone else's battle: the bot plays only your own", 'no answer': 'The moves are not coming back from our server (your connection, or ours): the bot plays again when they do', 'no hand': 'Waiting for your cards (if the game asks you to pick cards, pick them: the bot plays after)', 'game clock stopped': 'The game is frozen: waiting for Clash Royale to reconnect', 'side unknown': 'Cannot tell which side is yours in this battle yet'}

class Note:
    HOLD = 6.0

    def __init__(self) -> None:
        self.cause, self.since = ('', 0.0)

    def line(self, cause: str, now: float) -> str:
        if cause != self.cause:
            self.cause, self.since = (cause, now)
        return LINES.get(cause, '') if now - self.since >= self.HOLD else ''
FINE_MS, LATE_MS = (150, 190)

def speed(round_trips, ping_ms=None) -> dict:
    rts = sorted((float(x) for x in round_trips or () if x is not None))
    if len(rts) < 8:
        return {}
    med, p95 = (rts[len(rts) // 2], rts[min(len(rts) - 1, int(len(rts) * 0.95))])
    uneven = p95 >= 2.5 * med and p95 > 450
    if med < FINE_MS:
        level, line = ('good', f'Speed: good ({med:.0f} ms to our server and back)')
    elif med <= LATE_MS:
        level, line = ('fair', f'Speed: fair ({med:.0f} ms to our server and back): a few moves may come late')
    else:
        level = 'slow'
        if ping_ms is not None and ping_ms >= 0.6 * med:
            line = f'Speed: far from our server ({med:.0f} ms there and back per move): some moves will come late. That is distance, not your computer; a cable in place of Wi-Fi and no VPN are what can help on your side'
        else:
            why = 'our server is busy right now' if ping_ms is not None and med - ping_ms > 120 else 'the cause is not clear yet'
            line = f'Speed: slow ({med:.0f} ms to our server and back): some moves will come late. Source: {why}'
    if uneven:
        line += '. Your connection is uneven: a cable in place of Wi-Fi and no downloads help'
    return {'level': level, 'ms': round(med), 'line': line}
GAME = 'com.supercell.clashroyale'

def open_game(shell, wait=lambda s: None) -> str:
    if shell(f'pidof {GAME}').strip():
        return 'the game is running'
    shell(f'monkey -p {GAME} -c android.intent.category.LAUNCHER 1')
    wait(4)
    if shell(f'pidof {GAME}').strip():
        return 'opened (launcher)'
    activity = (shell(f'cmd package resolve-activity --brief {GAME}').strip().splitlines() or [''])[-1].strip()
    if '/' not in activity:
        return 'not opened: the game is not installed on this device, or Android does not name its start screen'
    shell(f'am start -n {activity}')
    wait(4)
    return 'opened (by its activity)' if shell(f'pidof {GAME}').strip() else 'not opened: Android did not start the game'

class LinkAsk:

    def __init__(self) -> None:
        self.tag, self.capture = ('', None)
        self.yes: set = set()
        self.no: set = set()

    def offer(self, tag: str, side: int, frame: dict) -> str:
        if not tag:
            return 'send'
        if tag in self.no:
            return 'declined'
        if tag != self.tag or self.capture is None:
            self.tag, self.capture = (tag, (side, frame))
        return 'send' if tag in self.yes else 'ask'

    def answer(self, tag: str, yes: bool) -> None:
        if not tag:
            return
        (self.yes if yes else self.no).add(tag)
        (self.no if yes else self.yes).discard(tag)

    def waiting(self) -> str:
        return self.tag if self.capture is not None and self.tag not in self.yes and (self.tag not in self.no) else ''

    def confirmed(self):
        return self.capture if self.capture is not None and self.tag in self.yes else None

    def done(self) -> None:
        self.tag, self.capture = ('', None)

class Switch:
    KEEP_S = 1800.0
    NOT_CAMP = 'A player can only be switched in a Training Camp battle.'
    NO_CALL = 'Switching the player in the app is not available yet. Ask support to change it.'
    LATER = 'A battle is under way with this key. The switch happens by itself when that battle has ended.'

    def __init__(self) -> None:
        self.until, self.done_at, self.retry_at, self.error = (0.0, 0.0, 0.0, '')
        self.ask = LinkAsk()

    def want(self, on: bool, now: float) -> None:
        self.until, self.error, self.retry_at = (now + self.KEEP_S if on else 0.0, '', 0.0)
        self.ask = LinkAsk()

    def wanted(self, now: float) -> bool:
        return now < self.until

    def waiting(self, now: float) -> str:
        return self.ask.waiting() if self.wanted(now) else ''

    def answer(self, tag: str, yes: bool) -> bool:
        if not tag or tag != self.ask.tag:
            return False
        self.ask.answer(tag, yes)
        return True

    def auto(self, now: float) -> None:
        if not self.wanted(now):
            self.until, self.error, self.retry_at = (now + self.KEEP_S, '', 0.0)

    def look(self, frame, side, tags: dict, now: float, any_mode: bool=False):
        kept = self.ask.confirmed()
        if kept is not None:
            return kept if now >= self.retry_at else None
        if not (frame and frame.get('battle_active')) or side not in (0, 1) or (not tags.get(side)):
            return None
        if 1 - side in tags and (not any_mode):
            self.error = self.NOT_CAMP
            return None
        self.error = ''
        self.ask.offer(tags[side], side, frame)
        return None

    def sent(self, result: str, now: float, words: str='') -> None:
        if result == 'unreached':
            self.retry_at = now + 10
            return
        if result == 'later':
            self.retry_at, self.error = (now + 20, self.LATER)
            return
        self.until, self.ask = (0.0, LinkAsk())
        self.error = '' if result == 'ok' else self.NO_CALL if result == 'missing' else words or 'Error 199'
        self.done_at = now if result == 'ok' else 0.0

    def done(self, now: float) -> bool:
        return 0 <= now - self.done_at < 60 if self.done_at else False

class Freeze:

    def __init__(self) -> None:
        self.since, self.tick = (None, None)

    def look(self, stalled: bool, in_battle: bool, tick, now: float):
        if stalled:
            if self.since is None:
                self.since, self.tick = (now, tick)
            return None
        if self.since is None:
            return None
        took, at = (now - self.since, self.tick)
        self.since = self.tick = None
        if took < 10:
            return None
        if in_battle and isinstance(tick, int) and isinstance(at, int) and (tick > at):
            how = 'the same battle went on'
        elif in_battle:
            how = 'another battle is on the screen'
        else:
            how = 'the battle is gone (it ended, or the game was closed or restarted)'
        return f'{took:.0f} s, from tick {at}: {how}'
