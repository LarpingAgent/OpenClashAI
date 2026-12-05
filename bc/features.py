"""State dict -> numeric feature vector.

Encoding (all floats, fixed length):
  scalars:        16
  hand slots:     4 x card_vocab_index   (0 = empty)
  own/foe counts: 2 x VOCAB counts (capped at 15)
  pending:        4 x (card_idx, cx/18, cy/32, active flag)
"""

from __future__ import annotations

import math
from collections import Counter

VOCAB_SIZE = 512          # card_id hash space; 0 reserved = unknown/empty
MAX_HAND = 4
MAX_PENDING = 4
N_SCALARS = 16
SCALAR_DIM = N_SCALARS + MAX_HAND + 2 * VOCAB_SIZE + MAX_PENDING * 4


def card_index(card_id: int) -> int:
    """Stable hash of a card_id into [1, VOCAB_SIZE)."""
    if not card_id:
        return 0
    return 1 + (int(card_id) * 2654435761 % (VOCAB_SIZE - 1))


def _clamp(v: float, hi: float) -> float:
    return max(0.0, min(hi, v))


def featurize(state: dict) -> list[float]:
    out: list[float] = []
    # --- scalars ---
    n_own = len(state.get("own_entities") or [])
    n_foe = len(state.get("foe_entities") or [])
    pending = state.get("pending") or []
    scalars = [
        state.get("tick", 0) / 4000.0,
        state.get("elixir", 0) / 10.0,
        state.get("elixir_spent", 0) / 50.0,
        state.get("elixir_wasted", 0) / 50.0,
        state.get("cards_played", 0) / 20.0,
        (state.get("next_deck_index", -1) + 1) / 9.0,
        state.get("deck_size", 0) / 8.0,
        state.get("foe_cards_played", 0) / 20.0,
        state.get("foe_elixir", 0) / 10.0,
        len(pending) / 8.0,
        n_own / 100.0,
        n_foe / 100.0,
        sum(1 for e in (state.get("own_entities") or []) if e.get("has_attack")) / 20.0,
        sum(1 for e in (state.get("foe_entities") or []) if e.get("has_attack")) / 20.0,
        sum(max(0, e.get("hp", 0)) for e in (state.get("foe_entities") or [])) / 200000.0,
        sum(max(0, e.get("hp", 0)) for e in (state.get("own_entities") or [])) / 200000.0,
    ]
    out.extend(scalars)
    # --- hand ---
    hand = (state.get("hand") or [])[:MAX_HAND]
    for i in range(MAX_HAND):
        out.append(float(card_index(hand[i]) if i < len(hand) else 0))
    # hand indices are categorical — keep them as separate float slots for now
    # (model treats them through an embedding-ish linear; v2 can embed properly)
    # --- entity card counts per side ---
    for key in ("own_entities", "foe_entities"):
        counts = Counter(card_index(e.get("card_id", 0)) for e in (state.get(key) or []))
        vec = [0.0] * VOCAB_SIZE
        for idx, c in counts.items():
            vec[idx] = min(c, 15) / 15.0
        out.extend(vec)
    # --- pending plays ---
    for i in range(MAX_PENDING):
        if i < len(pending):
            p = pending[i]
            out.extend([
                float(card_index(p.get("card_id", 0))),
                (p.get("cell_x", 0) or 0) / 17.0,
                (p.get("cell_y", 0) or 0) / 31.0,
                1.0,
            ])
        else:
            out.extend([0.0, 0.0, 0.0, 0.0])
    return out


def action_labels(plays: list[dict]):
    """First play -> (card_idx, cx, cy); no play -> (0,0,0)."""
    if not plays:
        return 0, 0, 0
    p = plays[0]
    return card_index(p["card_id"]), int(p["cell_x"]), int(p["cell_y"])


DIM = SCALAR_DIM
