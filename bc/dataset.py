"""Torch dataset over bc_samples.jsonl."""

from __future__ import annotations

import json
from pathlib import Path

import torch
from torch.utils.data import Dataset

from . import features


class BCSessionDataset(Dataset):
    def __init__(self, samples_path: str | Path, sessions: set[str] | None = None):
        self.rows = []
        with open(samples_path, encoding="utf-8") as fh:
            for line in fh:
                row = json.loads(line)
                if sessions and row.get("session") not in sessions:
                    continue
                self.rows.append(row)

    def __len__(self):
        return len(self.rows)

    def __getitem__(self, i):
        row = self.rows[i]
        x = torch.tensor(features.featurize(row["state"]), dtype=torch.float32)
        card, cx, cy = features.action_labels(row.get("plays") or [])
        return x, torch.tensor([1.0 if row.get("plays") else 0.0]), card, cx, cy, row.get("tick", 0)


def collate(batch):
    xs = torch.stack([b[0] for b in batch])
    play = torch.stack([b[1] for b in batch]).squeeze(-1)
    card = torch.tensor([b[2] for b in batch], dtype=torch.long)
    cx = torch.tensor([b[3] for b in batch], dtype=torch.long)
    cy = torch.tensor([b[4] for b in batch], dtype=torch.long)
    return xs, play, card, cx, cy
