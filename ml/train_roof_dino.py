#!/usr/bin/env python3
"""Train the DINOv2 roof classifier and export it to ONNX (dev only).

DINOv2-small (facebook/dinov2-small, Apache 2.0) with its last two transformer
blocks fine-tuned on our roof labels and a linear head on [CLS, mean patch].
Left one camera out at a time, it held 98.8-100% on the rig it never saw where
the old CNN fell to 78% (docs/ML_DATA_REFRESH_PLAN.md, 2026-12-08): the
pretrained features carry over to a new observatory, the small CNN did not.

Blocks 0-7 stay frozen, so their output tokens are computed once and cached
(float16 memmap, ~1.5 GB for 8,000 frames); each epoch only runs blocks 8-11.
The split is by whole observing night per camera (`roof_split`), so the test
figures are for nights the model never saw.

The exported graph takes the same input the app already makes for a model:
`resize_for_model(gray, 256)` then a 1-99 percentile stretch to [0, 1], shape
(1, 1, 256, 256). The resize to 224, the grey-to-RGB repeat and the ImageNet
normalisation are inside the graph, so inference needs numpy and onnxruntime
only. Outputs: the open-roof `logit`, shape (N,), and the 768-d [CLS, mean patch]
`features`, shape (N, 768), which the sky head reads (ml/train_sky_dino_heads.py -
retrain it after every roof retrain; the app refuses a head stamped for another
roof file).

    python ml/train_roof_dino.py --epochs 8

Needs torch and `transformers` (pip install transformers) on top of the app's
requirements; the shipped app needs neither.
"""
import argparse
import copy
import json
import random
import sys
import time
from pathlib import Path

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F
from astropy.io import fits
from transformers import AutoModel

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from ml.image_preprocess import resize_for_model  # noqa: E402
from ml.train_roof_classifier import load_dataset, roof_split  # noqa: E402
from ml.dataset_split import describe_split  # noqa: E402

BACKBONE = 'facebook/dinov2-small'
INPUT_SIZE = 256        # what the app hands the model (resize_for_model)
VIT_SIZE = 224          # 16 x 16 patches of 14 px
CUT = 8                 # blocks before this are frozen and cached
TRAINED_BLOCKS = 2
MEAN = (0.485, 0.456, 0.406)
STD = (0.229, 0.224, 0.225)


def percentile_stretch(img: np.ndarray) -> np.ndarray:
    p1, p99 = np.percentile(img, [1, 99])
    if p99 > p1:
        img = (img - p1) / (p99 - p1)
    return np.clip(img, 0, 1).astype(np.float32)


def model_input(fits_path: str) -> np.ndarray:
    with fits.open(fits_path, memmap=False) as hdul:
        data = hdul[0].data.astype(np.float32)
    return percentile_stretch(resize_for_model(data, INPUT_SIZE))


class PixelPrep(nn.Module):
    """(N, 1, 256, 256) in [0, 1] -> (N, 3, 224, 224) ImageNet-normalised."""

    def __init__(self):
        super().__init__()
        self.register_buffer('mean', torch.tensor(MEAN).view(1, 3, 1, 1))
        self.register_buffer('std', torch.tensor(STD).view(1, 3, 1, 1))

    def forward(self, x):
        x = F.interpolate(x, size=(VIT_SIZE, VIT_SIZE), mode='bilinear', align_corners=False)
        return (x.repeat(1, 3, 1, 1) - self.mean) / self.std


def run_block(block, h):
    out = block(h)
    return out[0] if isinstance(out, (tuple, list)) else out


class Stem(nn.Module):
    """Patch embedding + position embedding fixed at 224 px + the frozen blocks.

    The position table is interpolated once here rather than per call, so the
    exported graph carries no bicubic resize of it.
    """

    def __init__(self, base):
        super().__init__()
        emb = base.embeddings
        self.patch = copy.deepcopy(emb.patch_embeddings)
        self.cls = nn.Parameter(emb.cls_token.detach().clone())
        with torch.no_grad():
            dummy = torch.zeros(1, 1 + (VIT_SIZE // 14) ** 2, emb.cls_token.shape[-1])
            pos = emb.interpolate_pos_encoding(dummy, VIT_SIZE, VIT_SIZE)
        self.register_buffer('pos', pos.detach().clone())
        self.blocks = nn.ModuleList(copy.deepcopy(base.encoder.layer[:CUT]))

    def forward(self, pixels):
        h = self.patch(pixels)
        h = torch.cat([self.cls.expand(h.shape[0], -1, -1), h], dim=1) + self.pos
        for b in self.blocks:
            h = run_block(b, h)
        return h


class Top(nn.Module):
    """Blocks CUT..11 (the last TRAINED_BLOCKS trainable), final norm and head."""

    def __init__(self, base):
        super().__init__()
        self.frozen = nn.ModuleList(copy.deepcopy(base.encoder.layer[CUT:12 - TRAINED_BLOCKS]))
        self.trained = nn.ModuleList(copy.deepcopy(base.encoder.layer[12 - TRAINED_BLOCKS:12]))
        self.norm = copy.deepcopy(base.layernorm)
        for p in self.frozen.parameters():
            p.requires_grad = False
        self.head = nn.Linear(2 * base.config.hidden_size, 1)

    def features(self, h):
        """[CLS, mean patch] after the final norm: what the roof head and the sky head read."""
        for b in self.frozen:
            h = run_block(b, h)
        for b in self.trained:
            h = run_block(b, h)
        h = self.norm(h)
        return torch.cat([h[:, 0], h[:, 1:].mean(1)], dim=1)

    def forward(self, h):
        return self.head(self.features(h)).squeeze(-1)


class RoofDino(nn.Module):
    """Prepared frame in, open-roof logit out (training and evaluation)."""

    def __init__(self, stem, top):
        super().__init__()
        self.prep = PixelPrep()
        self.stem = stem
        self.top = top

    def forward(self, x):
        return self.top(self.stem(self.prep(x)))


class RoofDinoExport(nn.Module):
    """The exported graph: the open-roof logit, plus the features the sky head
    (ml/train_sky_dino_heads.py) reads, so one backbone pass serves both."""

    def __init__(self, model: RoofDino):
        super().__init__()
        self.model = model

    def forward(self, x):
        f = self.model.top.features(self.model.stem(self.model.prep(x)))
        return self.model.top.head(f).squeeze(-1), f


def build_token_cache(stem, samples, path: Path, dev):
    shape = (len(samples), 1 + (VIT_SIZE // 14) ** 2, stem.cls.shape[-1])
    if path.exists():
        toks = np.load(path, mmap_mode='r')
        if toks.shape == shape:
            print(f"Token cache reused: {path}", flush=True)
            return toks
        print(f"Token cache is for {toks.shape[0]} frames, rebuilding", flush=True)
        del toks
        path.unlink()
    toks = np.lib.format.open_memmap(path, mode='w+', dtype=np.float16, shape=shape)
    prep = PixelPrep().to(dev)
    t0, batch, start = time.time(), [], 0
    stem_half = copy.deepcopy(stem).to(dev).half().eval()

    def flush():
        nonlocal start
        x = torch.from_numpy(np.stack(batch)[:, None]).to(dev)
        with torch.no_grad():
            h = stem_half(prep(x).half())
        toks[start:start + len(batch)] = h.cpu().numpy()
        start += len(batch)
        batch.clear()

    for i, s in enumerate(samples):
        batch.append(model_input(s['fits_path']))
        if len(batch) == 64:
            flush()
        if (i + 1) % 500 == 0:
            print(f"  cached {i + 1}/{len(samples)} frames ({time.time() - t0:.0f} s)", flush=True)
    if batch:
        flush()
    toks.flush()
    return np.load(path, mmap_mode='r')


def predict(top, toks, idx, dev, bs=128):
    """Open probability for each row of `idx`, in `idx` order."""
    top.eval()
    order = np.argsort(idx)       # memmap reads are fastest in file order
    rows = idx[order]
    out = np.zeros(len(idx), dtype=np.float32)
    with torch.no_grad(), torch.autocast(dev.type, dtype=torch.float16, enabled=dev.type == 'cuda'):
        for i in range(0, len(rows), bs):
            x = torch.from_numpy(np.asarray(toks[rows[i:i + bs]])).to(dev).float()
            out[order[i:i + bs]] = torch.sigmoid(top(x).float()).cpu().numpy()
    return out


def scores(p, y):
    right = (p > 0.5) == y
    conf = np.where(y, p, 1 - p)
    return {
        'frames': int(len(y)),
        'acc': float(right.mean() * 100) if len(y) else float('nan'),
        'open': float(right[y].mean() * 100) if y.any() else float('nan'),
        'closed': float(right[~y].mean() * 100) if (~y).any() else float('nan'),
        'sure_right': float((right & (conf >= 0.7)).mean() * 100) if len(y) else float('nan'),
    }


def train(base, toks, labels, tr, va, epochs, dev, seed):
    torch.manual_seed(seed)
    np.random.seed(seed)
    random.seed(seed)
    top = Top(base).to(dev)
    opt = torch.optim.AdamW([
        {'params': top.head.parameters(), 'lr': 1e-3},
        {'params': list(top.trained.parameters()) + list(top.norm.parameters()), 'lr': 1e-5},
    ], weight_decay=0.05)
    scaler = torch.amp.GradScaler(enabled=dev.type == 'cuda')
    y = labels[tr]
    w = np.where(y, 1 / max(y.sum(), 1), 1 / max((~y).sum(), 1))
    w /= w.sum()
    best, best_state = float('inf'), None
    for ep in range(epochs):
        top.train()
        t0, losses = time.time(), []
        draw = np.random.choice(tr, size=len(tr), p=w)
        for i in range(0, len(draw), 64):
            j = np.sort(draw[i:i + 64])
            x = torch.from_numpy(np.asarray(toks[j])).to(dev).float()
            t = torch.from_numpy(labels[j].astype(np.float32)).to(dev)
            with torch.autocast(dev.type, dtype=torch.float16, enabled=dev.type == 'cuda'):
                loss = F.binary_cross_entropy_with_logits(top(x).float(), t)
            opt.zero_grad()
            scaler.scale(loss).backward()
            scaler.step(opt)
            scaler.update()
            losses.append(loss.item())
        p = np.clip(predict(top, toks, va, dev), 1e-6, 1 - 1e-6)
        yv = labels[va]
        vl = float(-np.mean(yv * np.log(p) + (1 - yv) * np.log(1 - p)))
        mark = ''
        if vl < best:
            best, mark = vl, '  * best'
            best_state = {k: v.detach().clone() for k, v in top.state_dict().items()}
        print(f"  epoch {ep + 1}/{epochs}  train loss {np.mean(losses):.4f}  val loss {vl:.4f}  "
              f"val acc {np.mean((p > .5) == yv) * 100:.1f}%  {time.time() - t0:.0f} s{mark}", flush=True)
    top.load_state_dict(best_state)
    return top


def export_onnx(model: RoofDino, path: Path):
    """fp32 ONNX at `path`, then the int8 copy the app ships beside it (`*_int8.onnx`).

    Dynamic int8 quantisation: 87 MB -> 22.5 MB and faster on CPU, with no roof
    decision changed on the 2026-12-08 test set.
    """
    from onnxruntime.quantization import QuantType, quantize_dynamic
    export = RoofDinoExport(model.float().cpu().eval()).eval()
    dummy = torch.rand(1, 1, INPUT_SIZE, INPUT_SIZE)
    torch.onnx.export(export, dummy, str(path), input_names=['image'], output_names=['logit', 'features'],
                      dynamic_axes={'image': {0: 'batch'}, 'logit': {0: 'batch'}, 'features': {0: 'batch'}},
                      opset_version=17, dynamo=False)
    int8 = path.with_name(path.stem + '_int8.onnx')
    quantize_dynamic(str(path), str(int8), weight_type=QuantType.QInt8)
    with torch.no_grad():
        ref = export(dummy)[0].numpy()
    return dummy.numpy(), ref


def main():
    ap = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    ap.add_argument('--data', type=Path, default=Path(r"D:\Pier Camera ML Data"))
    ap.add_argument('--out', type=Path, default=ROOT / 'ml' / 'models' / '_retrain_20261208')
    ap.add_argument('--epochs', type=int, default=8)
    ap.add_argument('--seed', type=int, default=0)
    ap.add_argument('--export-only', action='store_true',
                    help='re-export roof_dino_v2.pth from --out without training')
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    dev = torch.device('cuda' if torch.cuda.is_available() else 'cpu')

    base = AutoModel.from_pretrained(BACKBONE, use_safetensors=True).eval()
    if args.export_only:
        model = RoofDino(Stem(base), Top(base))
        model.load_state_dict(torch.load(args.out / 'roof_dino_v2.pth', map_location='cpu'))
        export_onnx(model, args.out / 'roof_classifier_v2.onnx')
        print(f"Exported {args.out / 'roof_classifier_v2.onnx'} and its int8 copy")
        return
    samples = load_dataset(args.data)
    print(f"{len(samples)} labelled frames", flush=True)
    stem = Stem(base).eval()
    toks = build_token_cache(stem, samples, args.out / f'dino_tokens_l{CUT}.npy', dev)

    labels = np.array([bool(s['label']) for s in samples])
    index = {id(s): i for i, s in enumerate(samples)}
    parts = roof_split(samples)
    print(describe_split(dict(zip(('train', 'val', 'test'), parts)),
                         label=lambda s: 'open' if s['label'] else 'closed'), flush=True)
    tr, va, te = (np.array([index[id(s)] for s in part]) for part in parts)
    print(f"\nTraining last {TRAINED_BLOCKS} blocks + head: train {len(tr)}, val {len(va)}, test {len(te)}", flush=True)
    top = train(base, toks, labels, tr, va, args.epochs, dev, args.seed)

    p = predict(top, toks, te, dev)
    cams = np.array([samples[i]['camera'] for i in te])
    report = {'overall': scores(p, labels[te]), 'per_camera': {}}
    print("\nTest accuracy on unseen nights:")
    o = report['overall']
    print(f"  all        {o['frames']:5} frames  acc {o['acc']:5.1f}%  open {o['open']:5.1f}%  "
          f"closed {o['closed']:5.1f}%  sure+right {o['sure_right']:5.1f}%")
    for cam in sorted(set(cams)):
        m = cams == cam
        r = scores(p[m], labels[te][m])
        report['per_camera'][cam] = r
        print(f"  {cam:16} {r['frames']:5} frames  acc {r['acc']:5.1f}%  open {r['open']:5.1f}%  closed {r['closed']:5.1f}%")

    model = RoofDino(stem, top.float().cpu())
    torch.save(model.state_dict(), args.out / 'roof_dino_v2.pth')
    onnx_path = args.out / 'roof_classifier_v2.onnx'
    x, ref = export_onnx(model, onnx_path)
    import onnxruntime as ort
    got = ort.InferenceSession(str(onnx_path), providers=['CPUExecutionProvider']).run(None, {'image': x})[0]
    report['onnx_max_abs_diff'] = float(np.abs(got - ref).max())
    report['onnx_mb'] = onnx_path.stat().st_size / 1e6
    print(f"\nExported {onnx_path} ({report['onnx_mb']:.1f} MB), ONNX vs torch max diff {report['onnx_max_abs_diff']:.2e}")
    (args.out / 'roof_dino_report.json').write_text(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
