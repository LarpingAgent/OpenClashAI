"""Compact BC policy: state vector -> play? + card + cell."""

from __future__ import annotations

import torch
from torch import nn

from . import features


class BCPolicy(nn.Module):
    def __init__(self, dim: int = features.DIM, hidden: int = 256):
        super().__init__()
        self.body = nn.Sequential(
            nn.Linear(dim, hidden), nn.ReLU(),
            nn.Linear(hidden, hidden), nn.ReLU(),
        )
        self.play = nn.Linear(hidden, 1)
        self.card = nn.Linear(hidden, features.VOCAB_SIZE + 1)
        self.cell_x = nn.Linear(hidden, 18)
        self.cell_y = nn.Linear(hidden, 32)

    def forward(self, x):
        h = self.body(x)
        return {
            "play": self.play(h).squeeze(-1),
            "card": self.card(h),
            "cell_x": self.cell_x(h),
            "cell_y": self.cell_y(h),
        }
