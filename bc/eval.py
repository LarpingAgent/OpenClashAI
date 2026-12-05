"""Evaluate a trained BC policy on held-out samples."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import torch

from .dataset import BCSessionDataset, collate
from .model import BCPolicy
from . import features


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("samples", type=Path)
    p.add_argument("model", type=Path)
    args = p.parse_args(argv)

    ckpt = torch.load(args.model, map_location="cpu", weights_only=False)
    model = BCPolicy(hidden=ckpt.get("dim", 256))
    model.load_state_dict(ckpt["state_dict"])
    model.eval()

    ds = BCSessionDataset(args.samples)
    tp = fp = fn = tn = 0
    card_ok = card_n = x_ok = y_ok = xy_ok = 0
    with torch.no_grad():
        for i in range(0, len(ds), 256):
            batch = [ds[j] for j in range(i, min(i + 256, len(ds)))]
            x = torch.stack([b[0] for b in batch])
            play = torch.tensor([float(b[1][0]) for b in batch])
            card = torch.tensor([b[2] for b in batch])
            cx = torch.tensor([b[3] for b in batch])
            cy = torch.tensor([b[4] for b in batch])
            out = model(x)
            pred = torch.sigmoid(out["play"]) > 0.5
            gold = play > 0.5
            tp += int((pred & gold).sum()); fp += int((pred & ~gold).sum())
            fn += int((~pred & gold).sum()); tn += int((~pred & ~gold).sum())
            m = gold
            if m.any():
                pc = out["card"][m].argmax(1); px = out["cell_x"][m].argmax(1); py = out["cell_y"][m].argmax(1)
                card_ok += int((pc == card[m]).sum()); card_n += int(m.sum())
                x_ok += int((px == cx[m]).sum()); y_ok += int((py == cy[m]).sum())
                xy_ok += int(((px == cx[m]) & (py == cy[m])).sum())
    prec = tp / max(tp + fp, 1); rec = tp / max(tp + fn, 1)
    print(f"play: tp={tp} fp={fp} fn={fn} tn={tn}  precision={prec:.3f} recall={rec:.3f}")
    print(f"on true plays (n={card_n}): card-acc={card_ok/max(card_n,1):.3f} "
          f"x-acc={x_ok/max(card_n,1):.3f} y-acc={y_ok/max(card_n,1):.3f} xy-acc={xy_ok/max(card_n,1):.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
