#!/usr/bin/env python3
"""Train the sky head on the roof model's DINOv2 features and export it (dev only).

The roof v2 model (ml/train_roof_dino.py) outputs its 768-d [CLS, mean patch]
features beside the roof logit. The app runs it on every frame, so a sky model
reading those features costs one small MLP instead of a second network: about
1 ms and 1 MB, where the ResNet18 sky model it replaces is 45 MB and its own pass.

Shipped 2026-12-08 (docs/ML_DATA_REFRESH_PLAN.md): sky 89.2% on 436 frames from
unseen nights against 87.2% for the ResNet18 sky model, Partly Cloudy 68/93 against
52/93, and 91% with the 676MC left out of training where ResNet18 fell to 72%. The
six context values the v1 sky model takes (moon, night, hour, brightness) added
nothing, so the head reads features only. Caveat: the sky split is not the roof
split, and most sky test nights were roof training nights, so the fine-tuned blocks
under the head have seen those frames (with roof labels) - read 89.2% as a little
optimistic.

Features come from the int8 roof ONNX the app ships, run on each frame exactly as
the app runs it, so training and inference see the same numbers.

The exported head takes `features` (N, 768) and returns the v1 sky model's outputs
under the same names: sky_condition logits (N, 3), stars_visible logit (N, 1),
star_density in [0, 1] (N, 1), moon_visible logit (N, 1). The feature
standardisation is inside the graph. The roof file's SHA-256 is stamped into the
head's metadata (`roof_model_sha256`); the app refuses a head whose stamp does not
match the roof model it loaded, so retrain this after every roof retrain.

    python ml/train_sky_dino_heads.py
"""
import argparse
import json
import random
import sys
import time
from collections import Counter
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from astropy.io import fits

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ml.roof_classifier_dino import RoofDinoClassifier  # noqa: E402
from ml.sky_dataset import SKY_CONDITIONS, SKY_TO_IDX  # noqa: E402
from ml.train_sky_classifier import _split_samples, load_dataset  # noqa: E402

FEATURES = 768
HIDDEN = 256
LOSS_WEIGHTS = {'sky': 1.0, 'stars': 0.5, 'density': 0.3, 'moon': 0.5}


class SkyHead(nn.Module):
    """Standardise, one hidden layer, the four v1 sky outputs."""

    def __init__(self, mean, std):
        super().__init__()
        self.register_buffer('mean', torch.as_tensor(mean, dtype=torch.float32))
        self.register_buffer('std', torch.as_tensor(std, dtype=torch.float32))
        self.body = nn.Sequential(nn.Linear(FEATURES, HIDDEN), nn.GELU(), nn.Dropout(0.2))
        self.out = nn.Linear(HIDDEN, len(SKY_CONDITIONS) + 3)

    def raw(self, f):
        return self.out(self.body((f - self.mean) / self.std))

    def forward(self, f):
        o = self.raw(f)
        n = len(SKY_CONDITIONS)
        return o[:, :n], o[:, n:n + 1], torch.sigmoid(o[:, n + 1:n + 2]), o[:, n + 2:n + 3]


def frame_features(samples, roof_model: Path, cache: Path) -> np.ndarray:
    """(N, 768) features from the shipped roof ONNX, cached by file list and roof file.

    The cache is keyed by the roof file's SHA-256 too: reused after a roof retrain,
    it would train the head on the old roof's features and then stamp it for the
    new one, which is exactly the mismatch the stamp exists to stop."""
    from ml.sky_classifier_dino import file_sha256
    key = [str(s['image_path']) for s in samples]
    roof_sha = file_sha256(roof_model)
    if cache.exists():
        z = np.load(cache, allow_pickle=False)
        if 'roof_sha256' in z.files and str(z['roof_sha256']) == roof_sha and list(z['paths']) == key:
            print(f"Features reused: {cache}", flush=True)
            return z['features']
    clf = RoofDinoClassifier.load(roof_model)
    names = [o.name for o in clf.session.get_outputs()]
    if 'features' not in names:
        raise SystemExit(f"{roof_model.name} has no 'features' output; re-export it with "
                         "ml/train_roof_dino.py --export-only")
    feats = np.zeros((len(samples), FEATURES), np.float32)
    t0 = time.time()
    for i, s in enumerate(samples):
        with fits.open(s['image_path'], memmap=False) as hdul:
            x = clf.preprocess_image(hdul[0].data.astype(np.float32))
        feats[i] = clf.session.run(['features'], {clf.input_name: x})[0][0]
        if (i + 1) % 500 == 0:
            print(f"  features {i + 1}/{len(samples)} ({time.time() - t0:.0f} s)", flush=True)
    np.savez(cache, features=feats, paths=np.array(key), roof_sha256=np.array(roof_sha))
    return feats


def targets(samples):
    return {
        'sky': np.array([SKY_TO_IDX[s['sky_condition']] for s in samples]),
        'stars': np.array([float(bool(s['stars_visible'])) for s in samples], np.float32),
        'density': np.array([float(s.get('star_density') or 0.0) for s in samples], np.float32),
        'moon': np.array([float(bool(s['moon_visible'])) for s in samples], np.float32),
    }


def train_head(X, Y, tr, va, seed, epochs, dev):
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    mu, sd = X[tr].mean(0), X[tr].std(0) + 1e-6
    head = SkyHead(mu, sd).to(dev)
    Xt = torch.from_numpy(X).to(dev)
    Yt = {k: torch.from_numpy(v).to(dev) for k, v in Y.items()}
    counts = Counter(Y['sky'][tr].tolist())
    n = len(SKY_CONDITIONS)
    raw = np.array([(len(tr) / (n * max(counts.get(i, 0), 1))) ** 0.5 for i in range(n)])
    weight = torch.tensor(raw / raw.mean(), dtype=torch.float32, device=dev)
    opt = torch.optim.AdamW(head.parameters(), lr=1e-3, weight_decay=0.05)

    def loss_of(idx):
        sky, stars, dens, moon = head(Xt[idx])
        return (LOSS_WEIGHTS['sky'] * F.cross_entropy(sky, Yt['sky'][idx], weight=weight)
                + LOSS_WEIGHTS['stars'] * F.binary_cross_entropy_with_logits(stars[:, 0], Yt['stars'][idx])
                + LOSS_WEIGHTS['density'] * F.mse_loss(dens[:, 0], Yt['density'][idx])
                + LOSS_WEIGHTS['moon'] * F.binary_cross_entropy_with_logits(moon[:, 0], Yt['moon'][idx]))

    tr_t, va_t = torch.from_numpy(tr).to(dev), torch.from_numpy(va).to(dev)
    best, state = float('inf'), None
    for _ in range(epochs):
        head.train()
        perm = tr_t[torch.randperm(len(tr_t), device=dev)]
        for i in range(0, len(perm), 64):
            loss = loss_of(perm[i:i + 64])
            opt.zero_grad()
            loss.backward()
            opt.step()
        head.eval()
        with torch.no_grad():
            vl = loss_of(va_t).item()
        if vl < best:
            best, state = vl, {k: v.detach().clone() for k, v in head.state_dict().items()}
    head.load_state_dict(state)
    return head.eval(), best


def evaluate(head, X, Y, idx, dev, cams):
    with torch.no_grad():
        sky, stars, _, moon = (t.cpu().numpy() for t in head(torch.from_numpy(X[idx]).to(dev)))
    pred, true = sky.argmax(1), Y['sky'][idx]
    rep = {'frames': int(len(idx)), 'sky': float(np.mean(pred == true) * 100),
           'stars': float(np.mean((stars[:, 0] > 0) == (Y['stars'][idx] > 0.5)) * 100),
           'moon': float(np.mean((moon[:, 0] > 0) == (Y['moon'][idx] > 0.5)) * 100),
           'per_class': {c: [int(((pred == i) & (true == i)).sum()), int((true == i).sum())]
                         for i, c in enumerate(SKY_CONDITIONS)},
           'per_camera': {}}
    for cam in sorted(set(cams[idx])):
        m = cams[idx] == cam
        rep['per_camera'][cam] = float(np.mean(pred[m] == true[m]) * 100)
    return rep


def export_head(head, path: Path):
    head = head.cpu().eval()
    dummy = torch.randn(1, FEATURES)
    torch.onnx.export(head, dummy, str(path), input_names=['features'],
                      output_names=['sky_condition', 'stars_visible', 'star_density', 'moon_visible'],
                      dynamic_axes={k: {0: 'batch'} for k in
                                    ('features', 'sky_condition', 'stars_visible', 'star_density', 'moon_visible')},
                      opset_version=17, dynamo=False)


def stamp_pairing(head_path: Path, roof_model: Path) -> str:
    """Write the roof file's SHA-256 into the head's ONNX metadata."""
    import onnx
    from ml.sky_classifier_dino import PAIRING_KEY, file_sha256
    digest = file_sha256(roof_model)
    model = onnx.load(str(head_path))
    kept = [p for p in model.metadata_props if p.key != PAIRING_KEY]
    del model.metadata_props[:]
    model.metadata_props.extend(kept)
    entry = model.metadata_props.add()
    entry.key, entry.value = PAIRING_KEY, digest
    onnx.save(model, str(head_path))
    return digest


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--data', type=Path, default=Path(r"D:\Pier Camera ML Data"))
    ap.add_argument('--roof-model', type=Path, default=ROOT / 'ml' / 'models' / 'roof_classifier_v2.onnx')
    ap.add_argument('--out', type=Path, default=ROOT / 'ml' / 'models' / '_retrain_20261208')
    ap.add_argument('--epochs', type=int, default=60)
    ap.add_argument('--seeds', type=int, default=3, help='train this many heads, keep the best on val')
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    dev = torch.device('cuda' if torch.cuda.is_available() else 'cpu')

    samples, _ = load_dataset(args.data)
    X = frame_features(samples, args.roof_model, args.out / 'sky_features_v2.npz')
    Y = targets(samples)
    cams = np.array([s['camera'] for s in samples])
    index = {id(s): i for i, s in enumerate(samples)}
    parts = _split_samples(samples, 0.15)
    tr, va, te = (np.array([index[id(s)] for s in p]) for p in parts)

    best = None
    for seed in range(args.seeds):
        head, vl = train_head(X, Y, tr, va, seed, args.epochs, dev)
        print(f"  seed {seed}: val loss {vl:.4f}", flush=True)
        if best is None or vl < best[1]:
            best = (head, vl, seed)
    head = best[0]
    rep = evaluate(head, X, Y, te, dev, cams)
    rep['seed'] = best[2]
    print(f"\nTest on unseen nights ({rep['frames']} frames): sky {rep['sky']:.1f}%  stars {rep['stars']:.1f}%  "
          f"moon {rep['moon']:.1f}%")
    print("  " + "  ".join(f"{c} {k}/{n}" for c, (k, n) in rep['per_class'].items()))
    print("  " + "  ".join(f"{c} {a:.1f}%" for c, a in rep['per_camera'].items()))

    path = args.out / 'sky_classifier_v2.onnx'
    export_head(head, path)
    rep['roof_model_sha256'] = stamp_pairing(path, args.roof_model)
    import onnxruntime as ort
    sess = ort.InferenceSession(str(path), providers=['CPUExecutionProvider'])
    got = sess.run(None, {'features': X[te[:16]]})[0]
    with torch.no_grad():
        ref = head.cpu()(torch.from_numpy(X[te[:16]]))[0].numpy()
    rep['onnx_max_abs_diff'] = float(np.abs(got - ref).max())
    rep['onnx_kb'] = path.stat().st_size / 1e3
    print(f"Exported {path} ({rep['onnx_kb']:.0f} kB), ONNX vs torch max diff {rep['onnx_max_abs_diff']:.1e}")
    (args.out / 'sky_dino_report.json').write_text(json.dumps(rep, indent=2))


if __name__ == '__main__':
    main()
