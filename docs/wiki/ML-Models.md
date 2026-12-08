# ML Models

PFR Sentinel includes two machine learning models that analyse pier camera frames as they are captured: a **Roof Classifier** that detects whether the observatory roof is open or closed, and a **Sky Classifier** that assesses sky conditions while the roof is open. Both run locally on your PC; no cloud service or internet connection is involved.

ML analysis is a Beta feature and is off by default. Turn it on with **Enable ML Analysis** in the **ML Models (Beta)** card on the [Image Processing](Image-Processing) tab. It is part of the released application, not a developer-only feature.

---

## Models

### Roof Classifier

Decides whether the roof is open or closed from the pier camera image.

> **New in the next release** — not available in version 3.8.0 or earlier.
>
> The roof classifier is now built on DINOv2, an image model pretrained by Meta on 142 million photos, with its last layers trained on pier camera frames from several observatories. Its strength is rigs it has never seen: with a whole camera left out of training it still read that camera's frames 98.8–100% right, where the previous model fell to 78% on one of them. It looks at the image only; the context values below are no longer used for the roof. The model file is 22.5 MB and takes about 25 ms per frame.

| Property | Value |
|----------|-------|
| Input | Frame reduced to 256x256 greyscale (centre-cropped to a square first) |
| Output | Open or Closed, with a confidence percentage |
| Accuracy | 99.9% on 1,413 test frames from three cameras, taken on nights the model never trained on (December 8, 2026 model) |

In version 3.8.0 and earlier the roof model is a small network that reads a 128x128 frame plus four context values:

| Context value | Description |
|---------------|-------------|
| Corner-to-centre ratio | Brightness of the frame corners compared with the centre. A closed roof tends to be evenly dark; an open sky has a gradient. |
| Median brightness | Overall frame brightness, scaled correctly for 8-bit and 16-bit frames. |
| Night flag | Whether it is astronomical night at your location (sun more than 18° below the horizon), from the latitude and longitude in [Weather Setup](Weather-Setup). With no location set, the PC clock between 22:00 and 05:00. |
| Hour | Hour of day from the PC clock. |

The sky classifier still uses these values; see below.

### Sky Classifier

Assesses the sky. It only runs when the roof classifier reports Open, because with the roof closed the camera can't see the sky.

> **New in the next release** — not available in version 3.8.0 or earlier.
>
> The sky classifier now reads the same DINOv2 image features the roof classifier computes, so both come from one pass over the frame and sky adds about a millisecond. On nights neither model had trained on it is right 89% of the time against 87% for the previous model, and Partly Cloudy goes from 52 to 68 of 93 test frames. With a whole camera left out of training it held 91% where the previous model fell to 72%. It looks at the image only; the context values below are no longer used. The model file is 0.8 MB.

The table and context values below describe the sky classifier in version 3.8.0 and earlier.

| Property | Value |
|----------|-------|
| Input | Frame reduced to 384x384 greyscale, plus 6 context values |
| Output | Sky condition, whether stars are visible, star density, whether the moon is visible |
| Accuracy (sky condition) | 90.3% overall on a held-out test set of 472 frames from three cameras: Clear 95.5% (360 of 377), Partly Cloudy 55 of 79, Overcast 11 of 16; 88.7% on the 141 test frames added since the September 27, 2026 model, against 75.2% for that model (December 5, 2026 model) |

> **New in the next release** — not available in version 3.7.7 or earlier.
>
> The sky classifier is now built on an image-recognition network pre-trained on general photographs and fine-tuned on pier camera frames, instead of a network trained from nothing. On frames neither model had seen, it is right 86% of the time against 70% for the June model, and Partly Cloudy went from 54% to 71%. The same network trained from nothing scores exactly like the June model, so the gain comes from the pre-training. It costs about 4 ms more per frame on a CPU.

| Output | Values |
|--------|--------|
| Sky condition | Clear, Partly Cloudy, Overcast |
| Stars visible | Yes / No |
| Star density | 0.0 (none) to 1.0 (dense star field) |
| Moon visible | Yes / No |

The sky classifier uses the same four context values as the roof classifier, plus:

| Context value | Description |
|---------------|-------------|
| Moon illumination | Current moon phase as a percentage |
| Moon is up | Whether the moon is above the horizon at your location |

"Moon is up" needs latitude and longitude in the **Weather API** card on the [Settings](Settings) tab (see [Weather Setup](Weather-Setup)). Without coordinates the model is always told the moon is down.

Non-square frames are centre-cropped to a square before they are reduced, so the image isn't squashed.

---

## Accuracy and Limitations

- **Trained on three pier cameras.** Both models were trained on frames from a ZWO ASI676MC (square frames) and two community rigs with wide frames, a ZWO ASI662MC and a ZWO ASI678MC. Other cameras, lenses, fields of view and enclosures may give noticeably different results. Watch the predictions for a few nights before relying on them.

  > **New in the next release** — not available in version 3.8.0 or earlier.
  >
  > The December 5, 2026 models add the ASI662MC and ASI678MC rigs. The September model had never seen an ASI678MC and read most of its closed-roof frames as open; the new roof model gets 91 of 92 of that camera's test frames right, against 69 for the September model.
- **Overexposure hurts roof detection.** In testing, the roof classifier's remaining errors were overexposed frames, typically bright daytime frames with the roof open. Bright moonlight on its own was not a significant cause of errors.
- **Moonlit clear nights can read as Partly Cloudy.** Moon glow and twilight wash out the sky in a way that looks like thin cloud. Much of the training data carries the same ambiguity, so treat Partly Cloudy on a bright-moon night with caution.
- **Partly Cloudy is the weakest class.** The December 8, 2026 model is right on 68 of 93 test frames from unseen nights (73%); the December 5 model got 55 of 79 (70%) on a test set that shared nights with its training. Thin cloud against a clear sky is a judgement call even for a person, and the labels carry that ambiguity. Overcast has only a handful of test frames, so its score is not a reliable estimate.
- **Time features use the PC clock.** Make sure the observatory PC's time and time zone are correct.
- **The models see the raw frame.** Predictions are made before stretching, brightness and overlays, so image processing settings don't affect them. Very underexposed or overexposed raw frames do.

---

## Using the Results

### Overlay Tokens

With ML enabled, these tokens can be used in text overlays (see [Overlay Tokens](Overlay-Tokens)):

| Token | Example Value |
|-------|---------------|
| `{ROOF_STATUS}` | Open (95%) |
| `{SKY_CONDITION}` | Clear (87%) |
| `{STARS_VISIBLE}` | Yes |
| `{STAR_DENSITY}` | High (0.85) |

While the roof is closed, the three sky tokens show `N/A`. **Star density** is labelled High above 0.6, Medium above 0.3, and Low otherwise.

### Live Monitoring

The status strip in [Live Monitoring](Live-Monitoring) has **Roof** and **Sky** tiles. Roof shows Open or Closed, and Sky shows the sky condition, each colour-coded. While the roof is closed, the Sky and Seeing tiles show "Roof closed". Both tiles show "Not configured" when ML is off.

#### Too Much Static

> **New in the next release** — not available in version 3.7.7 or earlier.

A frame that is almost entirely sensor noise gives the models nothing to judge. This is typical of a closed roof at night with the exposure at its maximum. On such a frame the roof model can report a low-confidence **Open**, and the sky model a confident **Clear**, when neither is true.

PFR Sentinel measures each frame for this. When a frame is only noise, the Roof tile turns amber and reads **Open · unreliable** or **Closed · unreliable**, the Sky tile reads **Too much static**, and hovering either tile explains why. The log records when it starts and stops.

This is a warning only. The roof reading, the overlay tokens, roof change notifications and the ASCOM safety file all still use whatever the models reported.

### Skipping Sky Features While the Roof Is Closed

> **New in the next release** — not available in version 3.7.7 or earlier.

With **Skip Sky Features When Roof Closed** on (the default), star detection and the [All-Sky Overlay](All-Sky-Overlay), including its background calibration, pause while the roof reads Closed. The roof has to read Closed on two frames in a row before they pause, matching the safety file and the roof alert, so one misread frame — typically when the exposure changes — does not blank the overlay. If your camera has no roof, for example an open-air all-sky camera, turn this off so a mistaken Closed reading can't switch those features off.

The roof reading is now corroborated by the frame itself. A frame flagged as sensor noise only, a frame exposed for less than the **Minimum exposure** floor, or a roof that reads Open while no stars are detected on three frames in a row also pauses those features — a misread Open on a lit roof, or an overcast sky, no longer gets constellation labels. The floors are on the All-Sky page; see [When the overlay is drawn](All-Sky-Overlay#when-the-overlay-is-drawn). A Closed reading is never overridden by detected stars.

The [Meteor Detection](Meteor-Detection) roof check is separate and does not follow this setting or the star check. With ML analysis on, meteor detection pauses whenever the roof is not reported Open, which includes Closed and uncertain (`N/A`) readings, and also when only the sky model loaded. See [Meteor Detection](Meteor-Detection#roof-gate) for details. The roof change notifications, the timelapse roof mode and the ASCOM safety file likewise follow the roof classifier alone.

### Imaging Conditions

> **New in the next release** — not available in version 3.8.0 or earlier.

The roof reading and the sky class feed the [imaging conditions](Imaging-Conditions) verdict the NINA plugin uses to pause a sequence under cloud, in camera and Directory Watch mode alike. Without ML the verdict has no roof reading, so turn off `require_roof_open` if your camera has no roof; see [Imaging Conditions](Imaging-Conditions#settings).

### Roof Change Notifications

[Discord](Discord-Integration) and [Hermes](Hermes-Notifications) can post a message when the roof opens or closes. A change is only reported after two consecutive frames agree, so a single misread frame doesn't trigger a notification.

### Timelapse Roof-Open Mode

The [Timelapse](Timelapse) tab has a **Roof Open (Beta)** recording window that records while the roof classifier reports the roof as open. ML analysis must be enabled for it to work.

### Image Library

The [Image Library](Image-Library) stores the roof and sky results with each frame and uses them to colour its night-by-night condition band.

### ASCOM Safety File (NINA Integration)

> **New in the next release** — not available in version 3.8.0 or earlier. Both settings are in the **Roof Safety Monitor** card on the [NINA & ASCOM](NINA-and-ASCOM) tab. In 3.8.0 and earlier they are in the ML Models card on Image Processing, labelled **ASCOM Safety File** and **File Path**.

PFR Sentinel can write the roof status to a text file watched by NINA's **GenericFile** safety monitor, so NINA can react when the roof closes. The file is written in camera capture mode only (ZWO Camera, or [Alpaca Camera](Alpaca-Camera) from the next release), not in Directory Watch mode.

| Setting | Default | Description |
|---------|---------|-------------|
| **ASCOM safety file** | Off | Write roof status to the file. |
| **File path** | `%LOCALAPPDATA%\PFRSentinel\RoofStatusFile.txt` | The file NINA monitors. Type a path or use **Browse**. |

File format:

```
Roof Status: OPEN
Confidence: 95%
Sky Condition: Clear (87%)
Updated: 2026-09-17 22:45:30
```

The **Confidence** line is left out when there is no roof reading, and the **Sky Condition** line when there is no sky result.

NINA GenericFile monitor configuration:
- Preamble: `Roof Status:`
- Safe trigger: `OPEN`
- Unsafe trigger: `CLOSED`

The file is designed to fail safe:

- **Only a confident Open is safe.** `OPEN` is written only when the roof reads Open with at least 70% confidence. A Closed reading, a low-confidence reading, or a frame where ML is switched off, the models aren't loaded or the prediction failed all count as unsafe. Losing the ML result therefore moves the file to `CLOSED` rather than leaving it stuck on a stale `OPEN`.
- **Two frames to change state.** The file only switches between `OPEN` and `CLOSED` after two consecutive frames agree, so one noisy frame can't flip it.
- **Starts unsafe.** After PFR Sentinel starts, the first write is always `CLOSED`, which also clears any `OPEN` left over from a previous run. It then needs two consecutive confident Open frames to switch to `OPEN`; if the very first frame is a confident Open, it counts as the first of the two.
- **Kept fresh.** While the status is steady, the file is rewritten every 5 minutes so NINA's maximum-file-age check doesn't treat a healthy session as stale. Set NINA's maximum age comfortably above both 5 minutes and your capture interval.
- **Write failures are reported.** If the file can't be written (bad path, disk problem), an error is logged and an "ASCOM Safety Write Failed" error notification is raised, which reaches Discord or Hermes if you have error notifications turned on there.

Because the file only changes when frames are processed, it can only be as current as your capture interval.

### Alpaca Safety Monitor

Added in version v3.8.0. From the next release it is set up in the **Roof Safety Monitor** card on the [NINA & ASCOM](NINA-and-ASCOM) tab; in 3.8.0 it is in the ML Models card on Image Processing.

PFR Sentinel can also serve the roof status as an **ASCOM Alpaca SafetyMonitor**, so any Alpaca client can use it directly: NINA (ASCOM Alpaca safety monitor), INDIGO A1 (ASCOM Alpaca Client driver), and others on Windows, macOS or Linux. No file or shared folder is needed. Like the file, it is fed in camera capture mode only (ZWO Camera, or [Alpaca Camera](Alpaca-Camera) from the next release). If your Alpaca camera's server also uses port 11111, see [Port 11111](Alpaca-Camera#port-11111-and-pfrs-own-safety-monitor).

| Setting | Default | Description |
|---------|---------|-------------|
| **Alpaca SafetyMonitor** | Off | Serve the roof status on the network as an Alpaca device named **PFR Sentinel Roof**. Underneath, the card shows the address it listens on ("Listening on 127.0.0.1:11111 …") and how to add it in NINA. |
| **Safe when** | Roof is open | What the device reports as safe. **Roof is open** follows the roof classifier, with the rules below. **Imaging conditions are OK** follows the [Imaging Conditions](Imaging-Conditions) grade instead: safe only while it reads OK (roof open and a sky worth imaging), unsafe while it is paused, recovering, switched off, or has had no recent frame. With this choice cloud makes NINA's safety triggers fire too, so check what your sequence does when the monitor goes unsafe (park, close the dome) before choosing it. Config key `verdict_source`: `roof` or `imaging_conditions`. |

By default it listens on **this computer only**, at `127.0.0.1:11111`. In a client on the same computer, add the server by hand as `127.0.0.1:11111`.

To share it with other machines, for example NINA on a separate PC, set `bind` to `0.0.0.0` (every network interface) or to one of this computer's addresses under `ml_models.alpaca_safety_monitor` in `config.json`. It then also answers Alpaca discovery (UDP port 32227) on that address, so clients on the network can find it on their own. Anyone who can reach that address can read the roof status and connect or disconnect the device, so only share it on a network you trust. The same config block sets the port, discovery and the staleness limit.

> **New in the next release** — **Safe when** is not available in version 3.8.0 or earlier.

With **Roof is open** it follows the same fail-safe rules as the file:

- **Only a confident Open is safe**, at the same 70% confidence, and only after **two consecutive frames** agree. A Closed reading, a low-confidence reading, or a frame where ML is off or failed all count as unsafe.
- **Starts unsafe.** It reports unsafe when PFR Sentinel starts and whenever it is switched back on, until two new confident Open frames arrive.
- **Goes unsafe when frames stop.** If no frame has been processed for 10 minutes (camera stopped, capture stalled), it reports unsafe until frames return. Keep your capture interval well under that.
- **Unsafe while disconnected.** As the Alpaca standard requires, a client that has not connected the device reads it as unsafe.

It runs alongside the ASCOM safety file. You can use either or both, and each makes its own decision from the same frames.

---

## Runtime

The models ship with the application and run with ONNX Runtime. They load when you turn on **Enable ML Analysis**, or at startup if it is already on. The status line in the ML card ("Status: ...") shows the result:

| Status | Meaning |
|--------|---------|
| ✓ Both models loaded | Roof and sky models ready |
| ✓ Roof model only | Sky model failed to load; roof results still available |
| ✓ Sky model only | Roof model failed to load. The sky model only runs when the roof reads Open, so no sky results are produced either |
| ✗ No models available | Neither model loaded; the reason is shown in brackets |
| ✗ Error: ... | Something went wrong while checking the models; the start of the error is shown |
| Disabled | ML analysis is off |

In ZWO Camera mode, ML results drive everything on this page. In Directory Watch mode the models provide the [overlay tokens](#overlay-tokens) and, from the next release, the roof and sky readings for [imaging conditions](#imaging-conditions); the Live Monitoring tiles, roof change notifications, the ASCOM safety file, the timelapse and meteor detection roof checks, and data contribution are ZWO Camera mode features.

> **New in the next release** — not available in version 3.8.0 or earlier.
>
> If a newer model file is missing or won't load, PFR Sentinel falls back to the older model and writes a warning to the log. The sky model is also tied to the roof model it was trained with: if the two don't match, the older sky model is used. To see which models are running, look for `ML Service: Loaded roof classifier from roof_classifier_v2.onnx` (and the sky line) near the top of the log, or read `ml_models` in the [web server's](Web-Server) `/status`. `roof_classifier_v1` there means the older roof model is deciding Open or Closed, and it is less reliable on an observatory it was not trained on. If a model starts failing on frames, one warning is logged, and a line follows when it works again.

Development builds can additionally save per-frame calibration data (FITS and JSON files with the model predictions) for retraining. That is a developer tool and is not part of the released application.

---

## Training Data

As of the September 27, 2026 models, the roof classifier was trained on 5,598 labelled pier camera frames, 1,000 of them new since June, with 1,632 sky labels rechecked by hand before the retrain. The sky classifier was trained on the 2,262 roof-open frames among them, which are dominated by clear nights. The June 2026 models used about 4,000 frames, reviewed to remove moon-glow and closed-roof mislabels.

Ground truth came from:

- The safety monitor state reported by NINA's Advanced API plugin
- OpenWeatherMap cloud cover and conditions
- Moon phase and position
- Manual labelling of sky condition, star visibility and moon visibility

---

## Community Data Contribution

An opt-in programme lets you contribute anonymous training data so future models work better across different cameras and observatories.

### How It Works

1. Turn on **Enable Data Contribution** in the **Community Data Contribution** card on the [Image Processing](Image-Processing) tab.
2. While capturing in ZWO Camera mode, PFR Sentinel saves at most one sample every 30 minutes.
3. Samples are stored locally in `%LOCALAPPDATA%\PFRSentinel\ml_contribution\`.
4. When you're ready, click **Export for Upload** to create a ZIP, then **Open Upload Form** and submit it through the Google Form.
5. After a successful upload, click **Clear** to delete the local samples.

Collection stops automatically at 500 samples (about 130 MB). This works whether or not **Enable ML Analysis** is on.

### What Each Sample Contains (about 265 KB)

- **FITS image**: 256x256 luminance-only, 32-bit float (about 260 KB). The caption in the app says about 80 KB, which is out of date.
- **Calibration JSON**: metadata and statistics (about 5 KB)

### Calibration Data Collected

| Field | Description |
|-------|-------------|
| Camera name | Model identifier, for example ZWO ASI676MC |
| Exposure, gain, bit depth, Bayer pattern | Capture parameters |
| Brightness statistics | Median, mean, percentiles and dynamic range |
| Spatial analysis | Corner-to-centre brightness ratio |
| Time context | Time of day, and that day's sun and moon rise and set times |
| Moon context | Phase, illumination and whether it is up |
| Roof state | The safety monitor state from NINA's Advanced API plugin, if NINA is running with the plugin available |
| Weather conditions | From OpenWeatherMap, if configured |

### What Is Removed

Before a sample is saved, these are stripped out:

- Coordinates and location names
- Weather city and location
- File paths
- All-sky camera addresses and file names

The sun and moon rise and set times are kept. Because they depend on where you are, they give a rough indication of your location.
