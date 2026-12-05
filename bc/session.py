"""Parse one viewer-session directory into decision-tick samples.

A sample is::

    {
        "tick": int,               # game tick (multiple of DECISION_TICKS)
        "state": {...},            # compact state dict (see features.py)
        "plays": [                 # our plays issued within PLAY_WINDOW_TICKS
            {"card_id": int, "cell_x": int, "cell_y": int, "issue_tick": int},
            ...
        ],
    }
"""

from __future__ import annotations

import io
import json
from pathlib import Path

DECISION_TICKS = 5
FIRST_DECISION_TICK = 90
# Commands take ~20 ticks from decision to execution; a play issued at
# issue_tick was decided around issue_tick - COMMAND_AGE_TICKS.
COMMAND_AGE_TICKS = 21
PLAY_WINDOW_TICKS = 30
GRID_W, GRID_H, CELL = 18, 32, 1000


def _iter_frame_lines(zst_path: Path):
    import zstandard

    stream = zstandard.ZstdDecompressor().stream_reader(open(zst_path, "rb"))
    for line in io.TextIOWrapper(stream, encoding="utf-8"):
        line = line.strip()
        if line:
            yield json.loads(line)


def _world_to_cell(x: int, y: int) -> tuple[int, int]:
    return min(max(int(x) // CELL, 0), GRID_W - 1), min(max(int(y) // CELL, 0), GRID_H - 1)


def load_plays(queue_path: Path, our_account_lo: int) -> list[dict]:
    """Dedupe our plays from queue.jsonl rows."""
    plays: dict[tuple, dict] = {}
    if not queue_path.is_file():
        return []
    for line in open(queue_path, encoding="utf-8"):
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        entries = (row.get("queue") or {}).get("entries") or []
        for q in entries:
            if int(q.get("account_lo") or -1) != our_account_lo:
                continue
            card_id = int(q.get("card_id") or 0)
            if card_id <= 0:
                continue
            cx, cy = _world_to_cell(int(q.get("x") or 0), int(q.get("y") or 0))
            key = (int(q.get("issue_tick") or 0), card_id, cx, cy)
            plays[key] = {
                "card_id": card_id,
                "cell_x": cx,
                "cell_y": cy,
                "issue_tick": int(q.get("issue_tick") or 0),
            }
    return sorted(plays.values(), key=lambda p: p["issue_tick"])


def _our_side(rec: dict) -> int | None:
    side = (rec.get("health") or {}).get("local_side")
    return int(side) if side in (0, 1) else None


def _our_account_lo(rec: dict, our_side: int) -> int | None:
    f = rec.get("frame") or {}
    for pl in f.get("players") or []:
        if int(pl.get("side", -1)) == our_side:
            acc = pl.get("account") or []
            if len(acc) == 2:
                return int(acc[1])
    return None


def iter_decision_states(zst_path: Path):
    """Yield (tick, record) keeping the latest frame per decision bucket."""
    last_by_tick: dict[int, dict] = {}
    for rec in _iter_frame_lines(zst_path):
        f = rec.get("frame") or {}
        if not f.get("battle_active"):
            continue
        tick = int(f.get("game_tick") or 0)
        if tick < FIRST_DECISION_TICK:
            continue
        bucket = tick - (tick % DECISION_TICKS)
        last_by_tick[bucket] = rec
    for tick in sorted(last_by_tick):
        yield tick, last_by_tick[tick]


def compact_state(rec: dict, our_side: int) -> dict:
    f = rec.get("frame") or {}
    players = {int(p.get("side", -1)): p for p in f.get("players") or []}
    me = players.get(our_side) or {}
    foe = players.get(1 - our_side) or {}
    hand_idx = [int(i) for i in (me.get("hand_deck_indices") or [])]
    deck = [int(c) for c in (me.get("deck_card_ids") or [])]
    hand = [deck[i] for i in hand_idx if 0 <= i < len(deck)]
    entities_own: list[dict] = []
    entities_foe: list[dict] = []
    for e in f.get("entities") or []:
        side = int(e.get("side", -1))
        if side not in (0, 1):
            continue
        ent = {
            "card_id": int(e.get("card_id") or 0),
            "x": int(e.get("x") or 0),
            "y": int(e.get("y") or 0),
            "hp": int(e.get("hp") or 0),
            "max_hp": int(e.get("max_hp") or 0),
            "kind": int(e.get("kind") or 0),
            "has_attack": int(e.get("has_attack") or 0),
            "deploy_remaining": int(e.get("deploy_remaining") or 0),
        }
        (entities_own if side == our_side else entities_foe).append(ent)
    pending = [
        {
            "card_id": int(q.get("card") or 0),
            "cell_x": int(q.get("a") or 0) // CELL,
            "cell_y": int(q.get("b") or 0) // CELL,
        }
        for q in (f.get("queue") or [])
        if int(q.get("side", -1)) == our_side and int(q.get("card") or 0) > 0
    ]
    return {
        "tick": int(f.get("game_tick") or 0),
        "elixir": int(me.get("elixir_raw") or 0) / 10000.0,
        "elixir_spent": int(me.get("elixir_spent") or 0),
        "elixir_wasted": int(me.get("elixir_wasted") or 0),
        "cards_played": int(me.get("cards_played") or 0),
        "next_deck_index": int(me.get("next_deck_index") or -1),
        "hand": hand,
        "deck_size": len(deck),
        "own_entities": entities_own,
        "foe_entities": entities_foe,
        "pending": pending,
        "foe_cards_played": int(foe.get("cards_played") or 0),
        "foe_elixir": int(foe.get("elixir_raw") or 0) / 10000.0,
    }


def parse_session(session_dir: str | Path):
    """Return (our_side, our_account_lo, [samples]) for one session dir."""
    session = Path(session_dir)
    zst = session / "frames.jsonl.zst"
    if not zst.is_file():
        return None, None, []
    our_side = our_lo = None
    states: list[tuple[int, dict]] = []
    for tick, rec in iter_decision_states(zst):
        if our_side is None:
            our_side = _our_side(rec)
            if our_side is None:
                continue
            our_lo = _our_account_lo(rec, our_side)
        states.append((tick, compact_state(rec, our_side)))
    if our_side is None or our_lo is None:
        return our_side, our_lo, []
    plays = load_plays(session / "queue.jsonl", our_lo)
    # assign each play to the decision tick that produced it
    plays_by_tick: dict[int, list[dict]] = {}
    for p in plays:
        d = p["issue_tick"] - COMMAND_AGE_TICKS
        d = max(d - (d % DECISION_TICKS), FIRST_DECISION_TICK)
        plays_by_tick.setdefault(d, []).append(p)
    samples = []
    for tick, state in states:
        samples.append({"tick": tick, "state": state, "plays": plays_by_tick.get(tick, [])})
    return our_side, our_lo, samples


def main(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, default=Path("bc_samples.jsonl"))
    args = parser.parse_args(argv)

    total = 0
    with open(args.out, "w", encoding="utf-8") as fh:
        for session in args.sessions:
            side, lo, samples = parse_session(session)
            for s in samples:
                fh.write(json.dumps({"session": str(session), "side": side, "account_lo": lo, **s}, separators=(",", ":")) + "\n")
            print(f"{session.name}: side={side} lo={lo} samples={len(samples)}")
            total += len(samples)
    print(f"total {total} samples -> {args.out}")
    return 0


if __name__ == "__main__":
    import sys

    raise SystemExit(main(sys.argv[1:]))
