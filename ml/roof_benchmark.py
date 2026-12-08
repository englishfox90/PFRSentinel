#!/usr/bin/env python3
"""
Leave-one-camera-out benchmark for roof classifiers (dev tool).

The production test split asks "a new night on a rig the model knows". A new
installation asks something harder: a rig the model has never seen. Each fold
here trains on every camera but one and scores the one left out, so the number
says how a model does on an unseen installation. A fourth fold leaves out only
the ASI676MC's Mac mini setup (Dec 2026 on), with the same camera's older frames
in training: same body, moved rig.

Two models, each with the same data, sampler, loss and val-loss selection:
  cnn128     the production RoofClassifierCNN, from scratch, 128 px
  resnet256  ImageNet-pretrained ResNet18 (one grey channel), 256 px, the same
             4 context values fused in

Images are cached in memory once (the collector's frames are 256 px already).
Progress prints every epoch; results land in a JSON beside --out.

    python ml/roof_benchmark.py                        # every fold, both models
    python ml/roof_benchmark.py --models resnet256 --folds 678MC
"""
import argparse
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
import torchvision
from astropy.io import fits

sys.path.insert(0, str(Path(__file__).parent.parent))

from ml.dataset_split import split_by_night  # noqa: E402
from ml.image_preprocess import resize_for_model  # noqa: E402
from ml.train_roof_classifier import RoofClassifierCNN, load_dataset  # noqa: E402

MAC_SETUP_FROM = '20261205'          # first night of the ASI676MC on the Mac mini
FOLDS = ('662MC', '676MC', '678MC', 'Mac setup')
MIN_CONFIDENCE = 0.7                 # the SafetyMonitor's default bar
SEED = 42


def is_mac(s):
    return s['camera'] == 'ZWO ASI676MC' and s['timestamp'] >= MAC_SETUP_FROM


def fold_split(samples, fold):
    """(train_pool, held_out) for one fold."""
    if fold == 'Mac setup':
        held = [s for s in samples if is_mac(s)]
    else:
        held = [s for s in samples if s['camera'].endswith(fold)]
    held_ids = {id(s) for s in held}
    return [s for s in samples if id(s) not in held_ids], held


# ── data ─────────────────────────────────────────────────────────────────────

def _normalise(img):
    p1, p99 = np.percentile(img, [1, 99])
    if p99 > p1:
        img = (img - p1) / (p99 - p1)
    return np.clip(img, 0, 1)


def build_cache(samples, size):
    """Percentile-normalised images at `size`, float16, in sample order."""
    out = np.zeros((len(samples), size, size), np.float16)
    t0 = time.time()
    for i, s in enumerate(samples):
        with fits.open(s['fits_path'], memmap=False) as h:
            data = h[0].data
        if data is not None:
            out[i] = _normalise(resize_for_model(data.astype(np.float32), size))
        if (i + 1) % 1000 == 0:
            print(f"  cached {i + 1}/{len(samples)} at {size} px ({time.time() - t0:.0f} s)", flush=True)
    return out


def meta_matrix(samples):
    return np.array([[s['metadata'].get('corner_to_center_ratio', 1.0),
                      s['metadata'].get('median_lum', 0.0),
                      s['metadata'].get('is_astronomical_night', 0),
                      s['metadata'].get('hour', 12) / 24.0] for s in samples], np.float32)


def augment(x):
    """Random flips and quarter turns per batch, on the device."""
    if random.random() < 0.5:
        x = x.flip(-1)
    if random.random() < 0.5:
        x = x.flip(-2)
    k = random.randint(0, 3)
    return torch.rot90(x, k, (-2, -1)) if k else x


# ── models ───────────────────────────────────────────────────────────────────

class ResNetRoof(nn.Module):
    """Pretrained ResNet18 trunk on one grey channel + the 4 context values."""

    def __init__(self):
        super().__init__()
        net = torchvision.models.resnet18(weights=torchvision.models.ResNet18_Weights.IMAGENET1K_V1)
        conv = net.conv1
        net.conv1 = nn.Conv2d(1, 64, conv.kernel_size, conv.stride, conv.padding, bias=False)
        with torch.no_grad():
            net.conv1.weight.copy_(conv.weight.sum(dim=1, keepdim=True))
        net.fc = nn.Identity()
        self.backbone = net
        self.fc_image = nn.Linear(512, 128)
        self.fc_meta = nn.Linear(4, 16)
        self.head = nn.Sequential(nn.Dropout(0.3), nn.Linear(128 + 16, 1))

    def forward(self, image, metadata):
        f = F.relu(self.fc_image(self.backbone((image - 0.449) / 0.226)))
        m = F.relu(self.fc_meta(metadata))
        return self.head(torch.cat([f, m], dim=1))


MODELS = {
    'cnn128': dict(size=128, epochs=30, build=lambda: RoofClassifierCNN(image_size=128)),
    'resnet256': dict(size=256, epochs=15, build=ResNetRoof),
}


def make_optimizer(name, model):
    if name == 'resnet256':
        head = [p for n, p in model.named_parameters() if not n.startswith('backbone.')]
        opt = torch.optim.AdamW([{'params': model.backbone.parameters(), 'lr': 1e-4},
                                 {'params': head, 'lr': 1e-3}], weight_decay=0.01)
        return opt, torch.optim.lr_scheduler.CosineAnnealingLR(opt, T_max=MODELS[name]['epochs'])
    opt = torch.optim.Adam(model.parameters(), lr=1e-3)
    return opt, torch.optim.lr_scheduler.ReduceLROnPlateau(opt, mode='min', patience=5, factor=0.5)


# ── train / score ────────────────────────────────────────────────────────────

def predict(model, images, meta, idx, device, batch=256):
    model.eval()
    out = []
    with torch.no_grad():
        for i in range(0, len(idx), batch):
            j = idx[i:i + batch]
            x = torch.from_numpy(images[j].astype(np.float32)).unsqueeze(1).to(device)
            m = torch.from_numpy(meta[j]).to(device)
            out.append(torch.sigmoid(model(x, m).squeeze(-1)).float().cpu().numpy())
    return np.concatenate(out) if out else np.zeros(0)


def train_one(name, images, meta, labels, train_idx, val_idx, device, batch=64):
    cfg = MODELS[name]
    torch.manual_seed(SEED)
    random.seed(SEED)
    np.random.seed(SEED)
    model = cfg['build']().to(device)
    opt, sched = make_optimizer(name, model)
    y = labels[train_idx]
    n_open, n_closed = y.sum(), len(y) - y.sum()
    crit = nn.BCEWithLogitsLoss(pos_weight=torch.tensor([n_closed / max(n_open, 1)], device=device))
    # Balanced draws, like the production trainer's WeightedRandomSampler.
    w = np.where(y, 1.0 / max(n_open, 1), 1.0 / max(n_closed, 1))
    w = w / w.sum()
    best, best_state, best_epoch = float('inf'), None, 0
    for epoch in range(cfg['epochs']):
        model.train()
        t0, losses = time.time(), []
        draw = np.random.choice(train_idx, size=len(train_idx), p=w)
        for i in range(0, len(draw), batch):
            j = draw[i:i + batch]
            x = augment(torch.from_numpy(images[j].astype(np.float32)).unsqueeze(1).to(device))
            m = torch.from_numpy(meta[j]).to(device)
            t = torch.from_numpy(labels[j].astype(np.float32)).to(device)
            opt.zero_grad()
            loss = crit(model(x, m).squeeze(-1), t)
            loss.backward()
            opt.step()
            losses.append(loss.item())
        p = np.clip(predict(model, images, meta, val_idx, device), 1e-6, 1 - 1e-6)
        yv = labels[val_idx]
        val_loss = float(-np.mean(yv * np.log(p) + (1 - yv) * np.log(1 - p)))
        val_acc = float(np.mean((p > 0.5) == yv))
        if isinstance(sched, torch.optim.lr_scheduler.ReduceLROnPlateau):
            sched.step(val_loss)
        else:
            sched.step()
        star = ''
        if val_loss < best:
            best, best_epoch, star = val_loss, epoch + 1, ' *'
            best_state = {k: v.detach().clone() for k, v in model.state_dict().items()}
        print(f"    {name} epoch {epoch + 1:2d}/{cfg['epochs']}  train {np.mean(losses):.4f}  "
              f"val {val_loss:.4f} acc {val_acc:.3f}  {time.time() - t0:.0f} s{star}", flush=True)
    model.load_state_dict(best_state)
    return model, best_epoch


def score(p, y):
    conf = np.where(y, p, 1 - p)
    right = (p > 0.5) == y
    return {
        'n': int(len(y)), 'n_open': int(y.sum()),
        'accuracy': float(right.mean()),
        'open_recall': float(right[y].mean()) if y.any() else None,
        'closed_recall': float(right[~y].mean()) if (~y).any() else None,
        # What the SafetyMonitor would act on: right AND at least MIN_CONFIDENCE sure.
        'confident_right': float(np.mean(right & (conf >= MIN_CONFIDENCE))),
        'min_conf_right': float(conf[right].min()) if right.any() else None,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("data_dir", nargs="?", default=r"D:\Pier Camera ML Data")
    ap.add_argument("--models", nargs="+", default=list(MODELS), choices=list(MODELS))
    ap.add_argument("--folds", nargs="+", default=list(FOLDS), choices=list(FOLDS))
    ap.add_argument("--epochs", type=int, default=0, help="Override every model's epochs (smoke tests)")
    ap.add_argument("--limit", type=int, default=0, help="Use only N samples (smoke tests)")
    ap.add_argument("--out", default="ml/models/_benchmark/roof_lococ.json")
    args = ap.parse_args(argv)
    if args.epochs:
        for cfg in MODELS.values():
            cfg['epochs'] = args.epochs

    device = torch.device('cuda' if torch.cuda.is_available() else 'cpu')
    samples = load_dataset(Path(args.data_dir))
    if args.limit:
        samples = random.Random(SEED).sample(samples, min(args.limit, len(samples)))
    labels = np.array([bool(s['label']) for s in samples])
    meta = meta_matrix(samples)
    print(f"{len(samples)} labelled frames, {labels.sum()} open, device {device}", flush=True)
    index = {id(s): i for i, s in enumerate(samples)}
    caches = {}
    results = []
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)

    for fold in args.folds:
        pool, held = fold_split(samples, fold)
        train_s, val_s, _ = split_by_night(pool, 0.0, 0.15)
        tr = np.array([index[id(s)] for s in train_s])
        va = np.array([index[id(s)] for s in val_s])
        te = np.array([index[id(s)] for s in held])
        print(f"\n=== fold: {fold} left out — train {len(tr)}, val {len(va)}, "
              f"held out {len(te)} ({labels[te].sum()} open) ===", flush=True)
        if len(te) == 0 or len(va) == 0:
            print("  skipped: nothing to hold out or validate on", flush=True)
            continue
        for name in args.models:
            size = MODELS[name]['size']
            if size not in caches:
                print(f"  building {size} px image cache...", flush=True)
                caches[size] = build_cache(samples, size)
            t0 = time.time()
            model, best_epoch = train_one(name, caches[size], meta, labels, tr, va, device)
            res = {'fold': fold, 'model': name, 'best_epoch': best_epoch,
                   'minutes': round((time.time() - t0) / 60, 1),
                   **score(predict(model, caches[size], meta, te, device), labels[te])}
            results.append(res)
            print(f"  >> {fold:9} {name:9} acc {res['accuracy']*100:5.1f}%  open {res['open_recall']}  "
                  f"closed {res['closed_recall']}  confident+right {res['confident_right']*100:5.1f}%", flush=True)
            out.write_text(json.dumps(results, indent=2), encoding="utf-8")
            del model
            torch.cuda.empty_cache()

    print("\n=== Unseen-camera accuracy (confident and right, at >= 0.7) ===")
    for fold in args.folds:
        cells = [f"{r['model']}: {r['accuracy']*100:5.1f}% ({r['confident_right']*100:5.1f}%)"
                 for r in results if r['fold'] == fold]
        print(f"  {fold:9} " + "   ".join(cells))
    print(f"\nResults: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
