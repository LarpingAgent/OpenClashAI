from __future__ import annotations
import json
import math
import random
from pathlib import Path
LIBRARY = Path(__file__).resolve().parent / 'data' / 'touch_library.json'
_REAL = None

def real() -> dict | None:
    global _REAL
    if _REAL is None:
        try:
            _REAL = json.loads(LIBRARY.read_text())['samples']
        except (OSError, ValueError, KeyError):
            _REAL = {}
    return _REAL or None
CARD_WOBBLE = 0.04
TILE_WOBBLE = 0.2
IDLE_GAP_S = (1.0, 5.0)
PLAY_MS = 40
STEP_MS = 6

class Finger:

    def __init__(self, width: int, height: int, rng: random.Random | None=None, recorded: bool=True):
        self.rng = rng or random.Random()
        self.real = real() if recorded else None
        self.width, self.height = (width, height)
        self.major = width * self.rng.uniform(0.11, 0.14)
        self.ratio = self.rng.uniform(0.68, 0.82)
        self.peak = self.rng.uniform(0.45, 0.7)
        self.right_handed = self.rng.random() < 0.85

    def direction(self, x: float) -> float:
        across = x / self.width - (0.85 if self.right_handed else 0.15)
        return max(-80.0, min(80.0, -55.0 * across * (1 if self.right_handed else -1) + self.rng.gauss(0, 6)))

    def stroke(self, x: float, y: float, hold_ms: int, drift_px: float=0.0, delay_ms: int=0, firm: float | None=None, size: float | None=None) -> list[tuple]:
        rng = self.rng
        peak = min(0.95, max(0.2, rng.gauss(self.peak, 0.08))) if firm is None else 0.2 + 0.7 * firm
        direction = self.direction(x)
        hold_ms, delay_ms = (int(hold_ms), int(delay_ms))
        steps = max(2, int(round(hold_ms / STEP_MS)))
        angle = rng.uniform(0, 2 * math.pi)
        dx, dy = (math.cos(angle) * drift_px, math.sin(angle) * drift_px)
        points, elapsed = ([], 0)
        for i in range(steps + 1):
            share = i / steps
            at = hold_ms * i // steps
            if firm is None:
                rise = share / 0.33 if share < 0.33 else 1.0 - (share - 0.33) / 0.67 * 0.65
                pressure = peak * max(0.15, rise)
                major = self.major * (0.75 + 0.35 * pressure / max(peak, 0.01))
            else:
                pressure = peak
                major = self.major * (0.8 + 0.4 * (0.5 if size is None else size))
            dt = delay_ms if i == 0 else at - elapsed
            elapsed = at
            points.append((int(dt), int(round(x + dx * share)), int(round(y + dy * share)), int(round(pressure * 255)), int(round(major)), int(round(major * self.ratio)), int(round(direction + rng.gauss(0, 1.5)))))
        return points

    def card_point(self, x: float, y: float, card_w: float, card_h: float, touch: dict | None=None) -> tuple[float, float]:
        if touch is not None:
            spacing = card_w / 0.15 * 0.19
            dx = touch['dx'] * spacing + self.rng.uniform(-CARD_WOBBLE, CARD_WOBBLE) * card_w
            dy = touch['dy'] * self.height + self.rng.uniform(-CARD_WOBBLE, CARD_WOBBLE) * card_h
            return (x + max(-0.45 * card_w, min(0.45 * card_w, dx)), y + max(-0.45 * card_h, min(0.45 * card_h, dy)))
        return (x + self.rng.uniform(-0.22, 0.22) * card_w, y + self.rng.gauss(0.05, 0.12) * card_h)

    def tile_point(self, tile: tuple[float, float], tile_size: tuple[float, float] | None) -> tuple[float, float]:
        if not tile_size:
            return tile
        return (tile[0] + self.rng.uniform(-TILE_WOBBLE, TILE_WOBBLE) * tile_size[0], tile[1] + self.rng.uniform(-TILE_WOBBLE, TILE_WOBBLE) * tile_size[1])

    def play(self, card: tuple[float, float], tile: tuple[float, float], card_size: tuple[float, float], tile_size: tuple[float, float] | None=None) -> list[list]:
        rng = self.rng
        tile = self.tile_point(tile, tile_size)
        gap = rng.randint(4, 10)
        if self.real:
            i = rng.randrange(len(self.real['plays']))
            hc, _g, ht = self.real['plays'][i]
            touch = rng.choice([h for h in self.real['hand'] if not h['idle']])
            tile_touch = self.real['tile'][min(i, len(self.real['tile']) - 1)]
            card_hold = max(8, min(26, round((PLAY_MS - gap) * hc / max(1.0, hc + ht))))
            cx, cy = self.card_point(card[0], card[1], *card_size, touch=touch)
            return [self.stroke(cx, cy, card_hold, firm=touch['press'], size=touch['size']), self.stroke(tile[0], tile[1], PLAY_MS - card_hold - gap, delay_ms=gap, firm=tile_touch['press'], size=tile_touch['size'])]
        card_hold = rng.randint(12, 22)
        tile_hold = PLAY_MS - card_hold - gap
        cx, cy = self.card_point(card[0], card[1], *card_size)
        return [self.stroke(cx, cy, card_hold, drift_px=rng.uniform(0, 2.2)), self.stroke(tile[0], tile[1], tile_hold, delay_ms=gap)]

    def button(self, point: tuple[float, float], hold_ms: float=34.0) -> list[list]:
        return [self.stroke(point[0], point[1], int(hold_ms))]

    def hover(self, card: tuple[float, float], card_size: tuple[float, float], max_ms: float=200.0) -> list[list]:
        if self.real:
            fits = [h for h in self.real['hand'] if h['idle'] and 20 <= h['hold'] <= max_ms]
            if fits:
                touch = self.rng.choice(fits)
                cx, cy = self.card_point(card[0], card[1], *card_size, touch=touch)
                return [self.stroke(cx, cy, int(round(touch['hold'])), firm=touch['press'], size=touch['size'])]
        cx, cy = self.card_point(card[0], card[1], *card_size)
        return [self.stroke(cx, cy, int(min(max_ms, self.rng.randint(60, 140))), drift_px=self.rng.uniform(0, 2.2))]

    def idle_every_s(self) -> float:
        return float((self.real or {}).get('idle_every_s') or 10.0)

    def idle_gap_s(self) -> float:
        return self.rng.uniform(*IDLE_GAP_S)

def line(strokes: list[list]) -> str:
    return 'stroke ' + ' | '.join((' '.join((' '.join((str(v) for v in point)) for point in stroke)) for stroke in strokes)) + '\n'

def duration_ms(strokes: list[list]) -> float:
    total = sum((point[0] for stroke in strokes for point in stroke))
    return total - strokes[0][0][0]

def check(rounds: int=2000, seed: int=1) -> dict:
    rng = random.Random(seed)
    worst = {'play_ms_off': 0.0, 'tile_px_off': 0, 'hold_out': 0, 'gap_out': 0, 'card_out': 0, 'drift_px': 0.0}
    for _ in range(rounds):
        finger = Finger(rng.choice((720, 1080, 1440)), 2560, rng)
        card, tile, size = ((rng.uniform(300, 1300), 2300.0), (rng.uniform(80, 1360), rng.uniform(300, 2000)), (240.0, 300.0))
        tile_size = (finger.width / 18.7, 38.9 * 2560 / 2000)
        strokes = finger.play(card, tile, size, tile_size)
        worst['play_ms_off'] = max(worst['play_ms_off'], abs(duration_ms(strokes) - PLAY_MS))
        worst['tile_px_off'] = max(worst['tile_px_off'], max((max(abs(p[1] - tile[0]) / tile_size[0], abs(p[2] - tile[1]) / tile_size[1]) for p in strokes[1])))
        worst['tile_moves'] = max(worst.get('tile_moves', 0), len({(p[1], p[2]) for p in strokes[1]}))
        card_hold = sum((p[0] for p in strokes[0][1:]))
        tile_hold = sum((p[0] for p in strokes[1][1:]))
        gap = strokes[1][0][0]
        worst['hold_out'] += not (2 <= card_hold <= 34 and 2 <= tile_hold <= 34)
        worst['gap_out'] += not 0 <= gap <= 33
        first, last = (strokes[0][0], strokes[0][-1])
        worst['card_out'] += not (abs(first[1] - card[0]) <= size[0] / 2 and abs(first[2] - card[1]) <= size[1] / 2)
        worst['drift_px'] = max(worst['drift_px'], math.hypot(last[1] - first[1], last[2] - first[2]))
    return worst
if __name__ == '__main__':
    print(check())
