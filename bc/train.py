"train BC policy on bc_samples.jsonl"""

from __future__ import annotations

import argparse
import json
import math
import random
import time
from pathlib import Path

import torch
import torch.nn.functional as F
from torch.utils.data import DataLoader, random_split

from .dataset import BCSessionDataset, collate
from .model import BCPolicy


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("samples", type=Path)
    p.add_argument("--epochs", type=int, default=30)
    p.add_argument("--batch", type=int, default=64)
    p.add_argument("--lr", type=float, default=1e-3)
    p.add_argument("--hidden", type=int, default=256)
    p.add_argument("--out", type=Path, default=Path("bc_policy.pt"))
    p.add_argument("--holdout", type=float, default=0.15)
    args = p.parse_args(argv)

    torch.manual_seed(0)
    ds = BCSessionDataset(args.samples)
    n_val = max(1, int(len(ds) * args.holdout))
    train_ds, val_ds = random_split(ds, [len(ds) - n_val, n_val])
    train_dl = DataLoader(train_ds, batch_size=args.batch, shuffle=True, collate_fn=collate, drop_last=True)
    val_dl = DataLoader(val_ds, batch_size=args.batch, collate_fn=collate)
    print(f"samples={len(ds)} train={len(train_ds)} val={len(val_ds)}")

    model = BCPolicy(hidden=args.hidden)
    opt = torch.optim.AdamW(model.parameters(), lr=args.lr, weight_decay=1e-4)
    sched = torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=args.epochs)

    pos_weight = torch.tensor([(len(train_ds) - sum(1 for r in train_ds if r[1] > 0.5)) / max(1, sum(1 for r in train_ds if r[1] > 0.5))])

    best = 0.0
    for epoch in range(args.epochs):
        model.train()
        tot = {"play": 0.0, "card": 0.0, "x": 0.0, "y": 0.0, "n": 0}
        t0 = time.time()
        for x, play, card, cx, cy in train_dl:
            out = model(x)
            played = play > 0.5
            loss_play = F.binary_cross_entropy_with_logits(out["play"], play, pos_weight=pos_weight.to(x.device))
            # card/cell losses only on ticks that actually played
            if played.any():
                loss_card = F.cross_entropy(out["card"][played], card[played])
                loss_x = F.cross_entropy(out["cell_x"][played], cx[played])
                loss_y = F.cross_entropy(out["cell_y"][played], cy[played])
            else:
                loss_card = loss_x = loss_y = out["play"].sum() * 0.0
            loss = loss_play + 0.5 * (loss_card + loss_x + loss_y)
            opt.zero_grad()
            loss.backward()
            opt.step()
            tot["play"] += float(loss_play); tot["card"] += float(loss_card)
            tot["x"] += float(loss_x); tot["y"] += float(loss_y); tot["n"] += 1
        sched.step()
        # validation: play detection accuracy + card acc on positives
        model.eval()
        vp = vc = vn = 0
        with torch.no_grad():
            for x, play, card, cx, cy in val_dl:
                out = model(x)
                pred = torch.sigmoid(out["play"]) > 0.5
                vp += int((pred == (play > 0.5)).sum())
                vn += play.numel()
                m = (play > 0.5)
                if m.any():
                    vc += int((out["card"][m].argmax(1) == card[m]).sum())
        acc = vp / max(vn, 1)
        card_acc = vc / max(1, int(sum(int((p>0.5).sum()) for _,p,_,_,_ in val_dl)))
        print(f"epoch {epoch+1}/{args.epochs} loss play={tot['play']/tot['n']:.3f} card={tot['card']/tot['n']:.3f} "
              f"x={tot['x']/tot['n']:.3f} y={tot['y']/tot['n']:.3f} | val play-acc={acc:.3f} card-acc={card_acc:.3f} ({time.time()-t0:.0f}s)")
        if acc > best:
            best = acc
            torch.save({"state_dict": model.state_dict(), "dim": args.hidden}, args.out)
    print(f"saved -> {args.out} (best play-acc {best:.3f})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
