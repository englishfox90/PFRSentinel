# PFR Sentinel ML Module

Machine learning model for automatic scene understanding and image stretch optimization.

## Overview

The PFR Sentinel ML model analyzes pier camera images to automatically determine:
1. **Roof state** (open/closed) - Primary classification
2. **Weather conditions** - Sky quality assessment  
3. **Celestial information** - Stars visibility, density, and moon presence

This enables automatic selection of optimal image stretch parameters for 24/7 unattended operation.

## Why This Model?

**The Core Problem**: The pier camera captures images in vastly different conditions:
- Daytime vs nighttime
- Roof open (sky visible) vs roof closed (dark enclosure)
- Clear skies vs cloudy/overcast
- Moon up vs moonless nights

Each scenario requires different image processing (stretch) parameters to produce quality output. Currently this requires manual intervention or pre-programmed schedules.

**The Solution**: Train a model to recognize these conditions from the pier camera image alone, then automatically select appropriate stretch recipes.

## Production Environment

### Local Model Integration

The ML model runs **locally** on the same machine as PFR Sentinel - it is NOT a cloud API. This enables:

- **Zero latency**: Direct integration with image processing pipeline
- **No internet required**: Works offline once model is trained
- **Privacy**: Images never leave the local machine
- **Real-time inference**: Can process every captured frame

The model will be loaded by PFR Sentinel at startup and called during the image processing pipeline to determine optimal stretch parameters.

### Available Inputs

**⚠️ CRITICAL**: In production, the model will ONLY have access to:

| Available | NOT Available |
|-----------|---------------|
| ✅ **Pier camera image** (full resolution) | ❌ Weather API |
| ✅ Image statistics (luminance, percentiles, corners) | ❌ Roof state from NINA |
| ✅ Timestamp / date | ❌ All-sky camera |
| ✅ Computed astral data (sun/moon ephemeris) | ❌ Any external sensors |

The model uses the **actual image pixels** (not just statistics) to analyze the scene. A vision model can directly see:
- Sky patterns vs dark enclosure
- Star fields and their distribution
- Cloud structures and gradients
- Moon glow and position

Image statistics serve as supplementary features, but the primary input is the image itself.

## Training Data Strategy

### Ground Truth Sources (Training Only)

During training, we collect rich context that won't be available in production:

| Source | Provides | Purpose |
|--------|----------|---------|
| **NINA API** | Roof open/closed state | Ground truth for roof classification |
| **Weather API** | Cloud %, conditions, humidity | Ground truth for weather inference |
| **All-Sky Camera** | Visual sky conditions | Ground truth when pier camera can't see sky |
| **Manual Labels** | Human verification | Corrects API errors, adds nuance |

### The All-Sky Camera's Role

When the roof is closed, the pier camera sees only darkness - it cannot determine weather conditions. However, the **all-sky camera** can see the actual sky regardless of roof state.

By correlating:
- All-sky observations (stars, clouds, moon) → Weather labels
- Pier camera statistics when roof closed → Input features

The model learns patterns like:
- "When pier camera shows uniform darkness with these statistics AND weather was cloudy, the all-sky showed clouds"
- Later in production: "I see similar pier camera statistics → likely cloudy conditions"

This allows the model to make weather inferences even when it can't directly see the sky.

## Development Phases

### Phase 1: Roof State Classification ✅ COMPLETE

**Goal**: Reliably detect if the roof is open or closed from pier camera image.

**Model Input**: Full pier camera image (resized to 128x128)

**What the model sees**:
- **Roof Open**: Sky gradient, possible stars/clouds, irregular brightness patterns
- **Roof Closed**: Uniform darkness, possibly telescope silhouette, no sky features

**Supplementary Features**:
- `corner_to_center_ratio` - Roof closed ≈ 1.0 (uniform), open < 0.95 (sky gradient)
- `median_lum` - Overall brightness
- Time of day context

**Results**: 100% accuracy on validation set

### Phase 2: Sky/Celestial Classification ✅ COMPLETE

**Goal**: Determine sky conditions and detect celestial objects when roof is open.

**Model Input**: Pier camera image (256x256) + metadata

**Predictions**:
- `sky_condition`: Clear, Mostly Clear, Partly Cloudy, Mostly Cloudy, Overcast
- `stars_visible`: Boolean
- `star_density`: 0-1 scale
- `moon_visible`: Boolean

**Training Strategy**: Trained on both pier camera (roof open only) AND all-sky camera images for increased dataset size, validated on pier camera only.

**Results**:
- Sky Condition: 85.3% accuracy
- Stars Visible: 91.2% accuracy  
- Moon Visible: 100% accuracy

### Phase 3: Dev Mode Integration ✅ COMPLETE

**Goal**: Write ML predictions into the Dev Mode calibration JSON export for validation.

This is the dev-only path. Production per-frame inference is `services/ml_service.py`
(`get_ml_service()`, `MLService.analyze_image`), enabled by `ml_models.enabled` and
shipped in every build; it does not depend on Dev Mode.

**Implementation**:
- Roof classifier runs on every captured frame
- Sky classifier runs only when roof is predicted OPEN
- Predictions saved to `calibration_*.json` files for future validation
- Configurable via `dev_mode.ml_predictions` settings

**Usage in the Dev Mode export**:
```python
from ui.controllers.ml_prediction import predict_roof_state, predict_sky_condition, get_ml_status

# Check ML availability
status = get_ml_status()
print(status['roof_classifier']['available'])  # True
print(status['sky_classifier']['available'])   # True

# Run predictions
roof_result = predict_roof_state(image, corner_analysis, time_context)
if roof_result['roof_open']:
    sky_result = predict_sky_condition(image, corner_analysis, time_context, moon_context)
```

**Config Settings** (in `config.json`):
```json
{
  "dev_mode": {
    "enabled": true,
    "ml_predictions": {
      "enabled": true,
      "roof_classifier": true,
      "sky_classifier": true
    }
  }
}
```

### Phase 4: Stretch Recipe Prediction (Future)

**Goal**: Output optimal image processing parameters.

**Output**: Stretch mode/recipe selection based on classified scene.

## Community Data Contribution

### Overview

To improve model accuracy across different camera setups and observatory configurations, users can opt-in to share anonymous training data. This feature collects lightweight samples that are compatible with our ML training pipeline.

### How It Works

1. **Enable in Settings** → ML Data Contribution → Enable Data Contribution
2. App automatically collects samples every 30 minutes while capturing
3. Samples stored locally in `%LOCALAPPDATA%\PFRSentinel\ml_contribution\`
4. User exports data when ready and uploads via Google Form
5. Collected data is anonymized (no GPS, file paths, or personal info)

### What Gets Collected

| Data | Size | Purpose |
|------|------|---------|
| **256×256 FITS image** | ~80 KB | Downscaled luminance for model training |
| **Calibration JSON** | ~5 KB | Metadata matching existing schema |

**Per-sample total**: ~85 KB (vs ~10 MB for full dev mode)

**Local limit**: 500 samples (~42 MB) before auto-pause

### Collected Fields (calibration JSON)

Same schema as dev mode but with privacy-sensitive fields removed:
- ✅ `camera` - Camera model name
- ✅ `exposure`, `gain`, `bit_depth` - Camera settings
- ✅ `stretch` - Luminance statistics (median, percentiles)
- ✅ `corner_analysis` - Spatial brightness analysis
- ✅ `time_context` - Time period (without GPS coordinates)
- ✅ `moon_context` - Moon phase/visibility
- ✅ `roof_state` - Ground truth from NINA (if available)
- ✅ `weather_context` - Weather conditions (if available)
- ❌ GPS coordinates - Removed for privacy
- ❌ File paths - Removed for privacy
- ❌ All-sky URLs - Removed for privacy

### How to Contribute

1. Go to **Settings** → scroll to **ML Data Contribution (Beta)**
2. Enable "Enable Data Contribution"
3. Let it collect while you use the app normally
4. When you have samples, click **"Export for Upload"**
5. Click **"Open Upload Form"** to open the Google Form
6. Upload the ZIP file
7. Click **"Clear Samples"** after successful upload

### Upload Form

**URL**: https://forms.gle/ZW5rEZC2eyQognDMA

### Config Settings

```json
{
  "ml_contribution": {
    "enabled": false,
    "min_interval_minutes": 30,
    "max_samples": 500
  }
}
```

## Directory Structure

```
ml/
├── README.md              # This file
├── labeling_tool.py       # GUI for efficient data labeling
├── label_report.py        # Dataset distribution analysis
├── schema.py              # Calibration data schema
├── context_fetchers.py    # Data collection utilities
├── train_model.py         # Model training (TODO)
├── predict.py             # Production inference (TODO)
└── models/                # Trained model storage
```

## Calibration Data Structure

Each sample consists of three files with matching timestamps:

```
calibration_20260105_220825.json  # Context + labels
lum_20260105_220825.fits          # Luminance FITS image
allsky_20260105_220825.jpg        # All-sky camera snapshot
```

### Auto-Collected Context (in calibration JSON)

| Section | Fields | Source |
|---------|--------|--------|
| **Image Stats** | percentiles, median_lum, dynamic_range | Image analysis |
| **Corner Analysis** | corner_to_center_ratio, rgb_corner_bias | Spatial analysis |
| **Time Context** | period, is_daylight, is_astronomical_night | Astral library |
| **Moon Context** | phase_name, illumination_pct, moon_is_up | Astral library |
| **Roof State** | roof_open, source | NINA API *(training only)* |
| **Weather Context** | condition, cloud_coverage_pct, is_clear | Weather API *(training only)* |

### Manual Labels (added via labeling tool)

```json
{
  "labels": {
    "roof_open": true,
    "sky_condition": "Mostly Clear",
    "clouds_visible": false,
    "stars_visible": true,
    "star_density": 0.7,
    "moon_visible": false,
    "labeled_at": "2026-01-07T14:30:00"
  }
}
```

## Dataset Requirements

### Current Collection Targets

| Category | Target | Purpose |
|----------|--------|---------|
| **Roof Open** | 200 | Learn open-roof characteristics |
| **Roof Closed** | 200 | Learn closed-roof characteristics |
| **Night + Open** | 150 | Primary imaging scenario |
| **Night + Closed** | 100 | Dark reference |
| **Day + Open** | 50 | Daytime sky |
| **Day + Closed** | 50 | Daytime internal |
| **Twilight** | 50 | Transition periods |
| **Clear Sky** | 100 | Best conditions |
| **Cloudy/Overcast** | 75 | Weather variation |
| **Moon Visible** | 75 | Moon detection |
| **High Star Density** | 50 | Milky Way nights |

### Run Label Report

```bash
python ml/label_report.py "D:\Pier Camera ML Data"
```

Shows current progress vs targets and recommends priority collection.

## Usage

### Labeling Workflow

```bash
# Launch labeling GUI
python ml/labeling_tool.py "D:\Pier Camera ML Data"
```

**Keyboard shortcuts** (Labeling tab):
- `Space` - Save & Next (accepts the pre-filled suggestion as-is)
- `A` / `←` - Previous, `D` / `→` - Next, `S` - Save, `Del` - Remove frame
- `R` - toggle roof, `1` / `2` / `3` - Clear / Partly Cloudy / Overcast (sets the cloud flag and opens the roof)
- `C` - clouds, `T` - stars, `M` - moon

**Features**:
- The image is framed in the colour of its roof tag — green open, red closed — with the tag
  written above it. Solid frame = saved label, dashed = suggestion or unsaved edit.
- Pre-fill priority is `ml/label_suggestion.py`: roof from NINA, then AI, then the roof CNN
  (NINA matched ~4,000 human labels 99.4 %, the AI 94.9 %, both agreeing 99.9 %); sky from the
  AI, then the sky CNN, then weather; stars/moon from the sky CNN.
- **⚡ Batch Confirm tab** — unlabeled frames grouped by suggested tag, 24 thumbnails a page.
  Click the ones that don't match, `Enter` labels the rest, `N` skips the page. By default only
  frames whose roof sources agree are offered. Labels written here carry
  `label_source: "batch_confirm"` (the form writes `"manual"`), so they can be audited or excluded.
- "Skip labeled" checkbox to process only new samples
- Shows the pier camera luminance frame (all-sky reference removed — models train on lum only)

**Housekeeping folders**: any folder starting with `_` (`_removed`, `_backup_scrub_*`, …) is
ignored by the tool, the AI pre-labeller and the training scripts (`ml/dataset_files.py`). They hold
same-named copies of the calibration JSONs; never search the data dir with a bare `rglob`.

### AI Pre-labeling (optional, speeds up review)

Claude Haiku (`claude-haiku-5-5`) pre-fills the two priority labels — **roof open**
and **cloud condition** — so you only review and confirm. Suggestions are written to
each calibration JSON as an `ai_suggestion` block and never overwrite a human label.
The answer is a JSON schema the API enforces, so a malformed reply can't happen.

Two ways to reach the model, picked automatically:
- **Claude Code CLI** (used when `claude` is on PATH): runs `claude -p` per frame,
  so it counts against the Claude subscription the CLI is signed in to. No API
  account needed.
- **Anthropic API** (otherwise): needs `ant auth login` or `ANTHROPIC_API_KEY`, and
  bills that Console account.

`$env:PFR_AI_LABEL_BACKEND = "cli"` or `"api"` forces one;
`$env:PFR_AI_LABEL_MODEL = "claude-sonnet-5-5"` changes the model (default
`claude-haiku-5-5`).

```bash
python ml/ai_prelabel.py --limit 20                  # sanity-check on 20 frames first
python ml/ai_prelabel.py --max-cost 1.00             # then the backlog, stopping at $1
```

Tokens and cost are tracked per frame (stored under `ai_suggestion.usage`), printed
as a running total, and summarised at the end with a projection for anything left;
the GUI shows the same summary when a run finishes. Measured on 2026-12-05: about
$0.0004 a frame (300-500 output tokens), so ~$0.70 for 1,750 frames, at ~40 frames
a minute with 3 workers. On the CLI backend that figure is the list-price value of
the subscription usage the run takes, not a bill.

The labeling tool then shows "🌐 AI-suggested" and pre-fills roof + sky condition.
Stars/moon/density stay on the existing CNN/heuristic suggestion.
`ml/validate_labels.py` re-checks human sky labels with a stronger model
(`claude-opus-5-5` by default).

You can also trigger the AI from inside the GUI (needs the same credentials):
- **Labeling tab** — the "🌐 AI Suggest (this frame)" button under the AI panel runs
  the model on the current frame and pre-fills the form.
- **Review Predictions tab** — "🌐 Run AI on filtered" runs the AI over the currently
  filtered rows (e.g. filter to "Missing AI suggestion" first). Both run on a
  background thread so the UI stays responsive.

The Review tab also adds AI columns (AI Pred / AI vs NINA / AI vs Label) and AI
filters ("AI disagrees with NINA", "AI disagrees with manual label", …) so you can
surface exactly the frames worth a second look.

### Jev label audit (optional, second opinion on existing labels)

TypeSafe's Jev is a text-only decision model: it never sees the frame, only the
numbers already in the calibration JSON (image statistics, exposure, moon, weather,
NINA roof state), and answers typed questions with calibrated probabilities. That
makes it useless as a label source and useful as an auditor — a confident
disagreement means either the label or the metadata is wrong.

```bash
$env:OPENROUTER_API_KEY = "sk-or-..."
python ml/jev_label_audit.py --dry-run       # print example states, no API calls
python ml/jev_label_audit.py --sample 200    # random subset first
python ml/jev_label_audit.py                 # every human-labelled frame, ~$0.10
python ml/jev_label_audit.py --no-nina       # image statistics only
```

Each verdict is stored under `jev_audit` in the frame's JSON (labels are never
touched; `--no-store` keeps the files untouched entirely), a report and a
`conflicts.csv` land in `<data dir>/_jev_audit/`, and responses are cached so a
re-run is free. In the labeling tool:

- **Labeling tab** — a "🎯 Jev Audit" panel shows the verdict beside the AI
  pre-label, and the banner flags a frame whose label Jev disputes. Jev never
  pre-fills the form.
- **Review Predictions tab** — Jev Roof / Jev Sky / Jev vs Label columns and the
  filters "Jev disagrees with manual label (roof / sky)", "Jev + NINA/AI all
  against manual label" (the likeliest label errors, listed first), "Has / Missing
  Jev audit". Double-click a row to open and fix it.

### Data Collection

Use the calibration collector (in PFR Sentinel dev mode) to capture samples:
- Runs every N seconds
- Captures pier camera luminance FITS
- Fetches all-sky snapshot
- Records weather, roof state, and astral context

**Priority scenarios to capture**:
1. Clear nights with roof open (stars visible)
2. Twilight transitions (dawn/dusk)
3. Various weather conditions
4. Moon rise/set periods

## Model Architecture (Planned)

### Approach: CNN + Metadata Fusion

The model combines:
1. **Vision backbone** (CNN/ViT) - Analyzes the actual image pixels
2. **Metadata branch** - Time context and computed features
3. **Fusion layer** - Combines visual and metadata features

```
┌─────────────────┐     ┌──────────────────┐
│  Pier Camera    │     │  Metadata        │
│  Image (256x256)│     │  (time, astral)  │
└────────┬────────┘     └────────┬─────────┘
         │                       │
    ┌────▼────┐             ┌────▼────┐
    │   CNN   │             │  Dense  │
    │ Backbone│             │  Layers │
    └────┬────┘             └────┬────┘
         │                       │
         └───────────┬───────────┘
                     │
              ┌──────▼──────┐
              │   Fusion    │
              │   Layer     │
              └──────┬──────┘
                     │
              ┌──────▼──────┐
              │  Predictions│
              │  (roof,sky, │
              │  stars,moon)│
              └─────────────┘
```

### Input Features (Production)

```python
# Primary input: the actual image
image = load_image("pier_camera_frame.fits")  # Resized to 256x256

# Secondary input: metadata features
metadata = {
    # Image statistics (computed from image)
    'median_lum': 0.0219,
    'p99_p50_ratio': 1.36,
    'corner_to_center_ratio': 0.974,
    'dynamic_range': 0.0092,
    
    # Time context (computed locally)
    'hour': 22,
    'is_astronomical_night': True,
    'moon_illumination': 0.85,
    'moon_is_up': False,
}
```

### Output Predictions

```python
predictions = {
    'roof_open': False,           # Phase 1
    'roof_confidence': 0.97,
    
    'sky_condition': 'Clear',     # Phase 2
    'clouds_likely': False,
    
    'stars_visible': False,       # Phase 3 (roof closed, can't see)
    'star_density': 0.0,
    'moon_visible': False,
    
    'recommended_stretch': 'night_dark',  # Phase 4
}
```

## Key Insights

### Roof Detection Heuristics

- `corner_to_center_ratio ≈ 1.0` → Roof closed (uniform darkness)
- `corner_to_center_ratio < 0.95` → Roof open (sky visible, gradient)
- Works well at night; daytime needs additional features

### Weather Correlation

The model learns correlations between:
- Historical weather patterns + pier camera statistics
- All-sky visual observations + image characteristics

This enables weather inference without real-time API access.

### Stretch Mode Mapping

| Scene | Recommended Stretch |
|-------|-------------------|
| Night + Open + Clear | High asinh, star enhancement |
| Night + Open + Cloudy | Moderate asinh, cloud detail |
| Night + Closed | Minimal stretch, dark reference |
| Day + Open | Low asinh, sky gradient |
| Day + Closed | Minimal stretch |
| Twilight | Adaptive based on brightness |

## PFR Sentinel Integration

### Loading the Model

```python
# In PFR Sentinel startup
from ml.predict import SceneClassifier

classifier = SceneClassifier.load("ml/models/scene_v1.onnx")
```

### Using in Image Pipeline

```python
# During image processing
def process_image(image_path):
    # Load image
    image = load_fits(image_path)
    
    # Get model prediction
    prediction = classifier.predict(image)
    
    # Select stretch based on prediction
    if prediction['roof_open']:
        if prediction['sky_condition'] == 'Clear':
            stretch = 'night_clear_sky'
        else:
            stretch = 'night_cloudy'
    else:
        stretch = 'roof_closed_dark'
    
    # Apply stretch
    processed = apply_stretch(image, stretch)
    return processed
```

### Model Format

The trained model will be exported as **ONNX** for:
- Fast inference without full ML framework
- Easy deployment (no PyTorch/TensorFlow runtime needed)
- Cross-platform compatibility

## Future Enhancements

1. **Continuous learning**: Update model with new samples over time
2. **Anomaly detection**: Flag unusual conditions (frost, light leaks)
3. **Quality scoring**: Rate output image quality for feedback loop
4. **Multi-camera support**: Transfer learning to new camera setups
5. **GPU acceleration**: Optional CUDA inference for faster processing
