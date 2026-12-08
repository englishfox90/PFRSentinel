# ML data refresh — Dec 2026

Plan for turning the frames collected since the Sep 27 retrain (#103) into the next
roof + sky model update. Survey taken 2026-12-05 from `D:\Pier Camera ML Data`.

## What's there

| | Frames |
|---|---|
| Labelled (all in the Sep 27 training set) | 5,598 |
| **Unlabelled, new since Aug 2026** | **1,743** |
| — with a `lum_*.fits` (usable) | 1,504 |
| — JSON only, no image (unusable) | 239 |

The unlabelled frames by camera:

| Camera | Frames | Sensor | Roof state from NINA | Notes |
|---|---|---|---|---|
| ASI662MC (community) | 1,268 | 1920×1080 | 495 have it, 773 don't | 111 have no `sun_times` |
| **ASI678MC (community, new)** | 463 | 3840×2160 | all 463 (334 open / 129 closed) | night only; **no labelled frames from this camera yet** |
| ASI676MC | 12 | 3552×3552 | none | |

By month: Aug 358, Sep 385, Oct 600, Nov 400. Nothing new arrived today. The 154 GB of
`raw_*.fits` are January full-resolution frames from your own rig, all already labelled.

Every new frame is one the current models have never seen, so this batch is also
the first honest test set since September.

## Finding: wide-sensor frames are squashed in collection but cropped in inference

- `services/ml_data_collector.py` `_downscale_image` block-averages with separate
  row and column factors: 1920×1080 becomes 7×4 blocks, so the stored 256×256 is the
  whole frame (minus the right 128 and bottom 56 px) **squashed** to a square.
- Live inference (`ml/image_preprocess.resize_for_model`) **centre-crops a square
  first**, then downsizes.
- The trainers call `resize_for_model` on the already-square 256×256, so it does
  nothing to them.

The result: every 16:9 frame trains on a squashed full frame, but the model sees a
centre-cropped one live. That's the 2,413 ASI662MC frames already in training, all
1,731 new wide frames, and the new ASI678MC rig. Square sensors (676MC) are fine.

Options:
1. **Fix the collector to call `resize_for_model`** (one-line change, matches inference
   going forward), and approximate the crop for existing wide frames from the stored
   256×256: columns 60–214 for 1920×1080, 56–200 for 3840×2160. Those slices are only
   about 150 columns wide, so they get upsampled horizontally, and the bottom ~5 % of
   the crop was never stored. The `_contribution.original_shape` field says which
   frames need it.
2. Leave the old frames as they are and fix the collector only. The training set stays
   mixed until new data replaces it.
3. Change inference to squash instead. **Rejected**: it would change what the 676MC
   models see.

Measure before choosing: Phase 2's per-camera baseline shows whether 662MC accuracy
actually trails 676MC. If it doesn't, option 2 is enough.

## Phases

### 0. Freeze and back up
- Zip every calibration JSON (same pattern as `_backup_timefix_*.zip`). This is the
  record of which frames were unlabelled before this round, used later for the
  unseen-slice comparison.
- Move the 239 JSON-only frames to `_removed/`.

### 1. Triage
- Score every new frame with `frame_static_score` and flag noise-only frames. These
  are the ones the roof model coin-flips on, so label them deliberately.
- 678MC `temperature_c` reads 27–73 at night: it's in °F (see side bugs). Not a model
  input, but it misleads the AI pre-labeller and the context panel.

### 2. Baseline the current models on the new frames
- Once the new frames are labelled (Phase 4), run the current production ONNX models on
  them, broken down **by camera** and **by night**. This is the number the retrain has
  to beat. It also answers the squash question and shows how far the 678MC is from
  anything the models have seen.

### 3. Pre-label
- Roof: NINA `roof_state` for the 958 frames that have it (the labelling tool already
  uses it to prefill the form). The 773 roof-less 662MC frames go to AI pre-label.
- Sky: run `ml/ai_prelabel.py` (OpenRouter) on all 1,504 frames.

### 4. Label (your time)
Use the labelling tool's Batch Confirm grid. Priority order:
1. **ASI678MC (463)**: a new camera with zero labels, so it's the biggest gain per frame.
2. ASI662MC without roof state (773).
3. Everything else.

Stop labelling before training starts. In September, labels saved mid-run shifted the
split.

### 5. Retrain
- **Hold out by night, not by frame.** Adjacent frames from one night in both train and
  test inflate the score, and the new frames make this worth doing properly. Also
  report a hold-out of the 678MC as an "unseen camera" figure.
- Sky: `ml/train_sky_backbone.py` (ResNet18). Roof: train 3 candidates with
  `ml/train_roof_classifier.py` and pick the best on held-out data, since that
  trainer isn't deterministic.
- Compare old and new on the slice neither has trained on (Phase 0 backup), per camera.

### 6. Ship
- Replace the ONNX files in `ml/models/`, run the `requires_ml_models` tests, update
  the accuracy figures in CLAUDE.md, and open a PR. If option 1 above is chosen, the
  collector fix ships in the same PR.

## Done (2026-12-05, branch `ml/haiku-prelabel-and-collector-fixes`)
- The collector now centre-crops (option 1's code half).
- Existing wide frames repaired by `ml/unsquash_wide_frames.py`: 4,144 frames (3,695
  662MC, 449 678MC) rebuilt to the centre square, ~5 % tighter than the live crop
  because the old code dropped the bottom rows, and softer side to side. Assumes
  full-resolution capture. Originals in `D:\Pier Camera ML Data backups\unsquash_20261205_232252.zip`;
  each rewritten FITS carries `UNSQUASH = T`. Labels untouched.
- AI roof suggestions below 0.7 confidence no longer pre-fill, vote or raise the
  mismatch banner (`label_suggestion.AI_MIN_ROOF_CONFIDENCE`): 98.1 % agreement
  with NINA above it, 62 % below.
- `temperature_c` is converted to Celsius.
- AI pre-label runs on Claude Haiku (`claude-haiku-5-5`, enforced JSON schema), not
  OpenRouter. `ml/jev_label_audit.py` stays on OpenRouter (a different service).
- Your upload landed: 1,757 unlabelled frames, every one with a `lum_*.fits`.

- Retrained 2026-12-05 with the unchanged trainers and defaults (~15 min, CUDA).
  On each trainer's held-out test split, old → new: roof 96.6% → 99.9% (678MC frames
  labelled since September 75.0% → 98.9%, almost all old errors a closed roof read as
  open); sky 85.2% → 90.3% (since-September frames 75.2% → 88.7%). Roof is the best of
  three runs (99.9 / 99.9 / 99.7). Verified through `services/ml_service.py`: it loads
  the new files and reproduces the same figures. Previous models kept in
  `ml/models/backup_20261205_pre_retrain/` (gitignored).

## Roof retrain on a night split (2026-12-07)
- The Dec 5 roof model misread an open sky on the 676MC, now on a Mac mini, as Closed
  (76 %). Its open-roof confidence slid from 0.98 to 0.54 over the evening of Dec 7;
  the old model stayed at 1.00. No open-roof frame from the Mac setup was in the data.
- The 99.9 % had hidden it: both trainers split frame by frame at random, so nearly
  every test frame had a twin from the same night in training. `ml/dataset_split.py`
  now splits whole observing nights (noon to noon), every k-th night per camera, so
  test nights are spread across every camera and month. Roof: 20 % test, 12 % val;
  sky: 15 % test.
- The 96 Mac frames (Dec 5-7, 19 open) were pre-labelled by Haiku ($0.04) and
  reviewed. Roof retrained, best of three: run 1, 99.9 % on unseen nights (662MC
  99.9, 676MC 100, 678MC 100); Dec 7 open frames back to >= 0.99.
- Honest check: a run with the Dec 7 night held out got only 5 of its 11 open frames
  right (every frame from 20:28 on read Closed). Two Mac nights are
  not enough to generalise; the installed model is sure on Dec 7 because it trained on
  it. Keep labelling Mac nights as they arrive and retrain.
- Dec 5 model kept in `ml/models/_retrain_20261207/live_dec5/` (gitignored).

## Roof model v2: DINOv2 (2026-12-08)
- Why: a small CNN trained from scratch learns each rig's look. Left one camera out at a
  time it fell to 78 % on the 662MC; a ResNet18 did no better (79.8 %). Frozen
  DINOv2-small features with a logistic regression held 98.8-100 % on every left-out
  camera; fine-tuning its last 2 blocks with our labels took the 662MC to 99.6 %. The
  last 4 blocks were no better than 2; arcsinh stretch and the 4 context values added
  nothing; a per-site kNN memory added little over the global model.
- Jamie Moon's Nov upload (509 frames: 390 x 662MC, 110 x 676MC) imported and labelled
  first: 7,937 labelled frames.
- `ml/train_roof_dino.py`: blocks 0-7 frozen and cached as float16 tokens, last 2 blocks
  + norm (lr 1e-5) and a linear head on [CLS, mean patch] (lr 1e-3), AdamW wd 0.05,
  class-balanced sampling, best epoch on val loss. Night split per camera: 99.93 % on
  1,413 test frames (one 662MC open frame at dusk read 0.25), 2 s per epoch on the GPU.
- Export: the graph takes the app's 256 px percentile-stretched plane and does the
  224 px resize, RGB repeat and ImageNet normalisation itself. int8 dynamic quantisation:
  86.7 MB -> 22.5 MB, 41 -> 25 ms/frame on 2 CPU threads, no decision changed on the
  test set or the 96 Mac frames (max probability shift 0.085).
- `ml_service` loads v2 when present, v1 otherwise; `RoofDinoClassifier.predict` keeps
  `RoofClassifier`'s call and `RoofPrediction`, so the gate, the safety monitor and the
  notifications see the same output.

## Sky model v2: a head on the roof model's DINOv2 features (2026-12-08)
- Leave one camera out, 3,522 open-roof frames: ResNet18 (the shipped sky trunk) vs
  DINOv2 last-2-blocks fine-tuned for sky. A tie on unseen nights (87.2 vs 86.2 %) and
  on 662MC / 678MC left out; with the 676MC left out ResNet18 fell to 71.5 %, DINOv2
  held 87.7 %. Partly Cloudy stuck at 52/93 for both.
- Then a 256-unit MLP on the *roof* v2 model's final features (no extra backbone pass):
  89.6 % on unseen nights, Partly Cloudy 73/93; 91 % with the 676MC left out; 83 % with
  the 662MC out (ResNet18 83.8); 88.6 % / 87.7 % on the 678MC / Mac folds (ResNet18
  94.6 / 94.7 - 331 and 19 frames). Linear heads lost 1-9 points; the 6 context values
  added nothing. Caveat: the roof blocks under the head saw every camera (roof labels
  only), so the left-out-camera sky folds are slightly optimistic.
- Shipped: `ml/train_sky_dino_heads.py` trains the head on features from the shipped
  int8 roof ONNX (re-exported with a `features` output; roof logits unchanged, max diff
  0) and exports `sky_classifier_v2.onnx` (0.8 MB, the v1 output names). Best of three
  seeds on val loss: sky 89.2 %, stars 94.0 %, moon 93.1 % on 436 frames from held-out
  nights; Clear 310/327, Partly Cloudy 68/93, Overcast 11/16. `analyze_image` with both
  v2 models: ~20 ms a frame.
- A sky head is tied to the roof model it was trained on: retrain it after every roof
  retrain. Enforced since the 2026-12-08 review: the exporter stamps the roof file's
  SHA-256 into the head (`roof_model_sha256`) and the app uses sky v1 when it does
  not match.
- Read 89.2 % as a little optimistic. The sky split is not the roof split: of the 436
  sky test frames, 341 come from roof training nights and 56 from roof validation
  nights, so the fine-tuned blocks under the head have seen them (with roof labels).
  Fix next retrain: one night assignment shared by both tasks.
- The 662MC / 678MC figures are on frames rebuilt by `ml/unsquash_wide_frames.py`
  (about 5 % tighter than the live crop), not live geometry. Simulated on 157 676MC
  frames cut to 16:9, the rebuild moved no roof decision but 13 of 81 sky classes.
  Expect sky on a wide sensor (the Mac rig at 1920x1080) to do worse than 89 % until
  natively collected wide frames are in the training and test sets.
- Overcast with the roof open is rare (16 test frames) and every model misses most of
  it on a camera it never saw. Partly Cloudy is still the weak class: label it, don't
  tune the model.

## Side bugs found
- `ui/controllers/context_fetchers.py:112` writes `temperature_c` from `temp_raw`,
  which is in the user's configured units, so an imperial rig stores °F under `_c`.
- Your own rig (676MC) contributed only 12 frames since August. It's worth checking
  whether the collector runs on the Mac mini.
