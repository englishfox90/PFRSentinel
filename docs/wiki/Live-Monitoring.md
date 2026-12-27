# Live Monitoring

Live Monitoring is the operational view of PFR Sentinel: the latest processed frame, its histogram, and a running feed of activity. Around it, the app bar, status strip, and telemetry bar are visible on every tab and give an at-a-glance picture of the camera, the sky, and the outputs. This page describes all of those, along with the window layout and navigation rail.

---

## Window Layout

From top to bottom the window has:

1. **App bar**: app name, pipeline status animation, notification bell, and the main Start/Stop button.
2. **Status strip**: tiles for Web, Discord, Roof, Sky, Weather, Seeing and (from the next release) Imaging, plus the capture/camera state.
3. **Content area**: the navigation rail on the left, then the page content.
4. **Telemetry bar**: disk space and the latest frame's exposure, gain, sensor temperature, and capture time.

How the content area is used depends on the page selected in the navigation rail:

| Selected page | Layout |
|---------------|--------|
| **Live Monitoring** | The preview fills the content area, with the [imaging conditions panel](#imaging-conditions-panel) beside it (click its header to collapse it to a rail that still shows the verdict; click the rail to open it again). The histogram, activity feed, and performance line are hidden to give the image maximum room. |
| **Capture**, **Image Processing**, **All-Sky**, **Meteor Tracker**, **Output**, **Timelapse**, **NINA & ASCOM**, **Logs** | The live panel (preview, histogram, activity feed) on the left and the selected page's settings on the right. Drag the divider between them to resize; the split is remembered. |
| **Overlays**, **Library**, **Settings** | The selected page fills the content area and the live panel is hidden. The Overlays page has its own preview. |

The app reopens on the page you were last using.

---

## App Bar

| Element | Description |
|---------|-------------|
| App name | PFR Sentinel icon and name. |
| Pipeline status | A small animation that appears while a session is running and shows which stage the current frame is at. Hover it for a description: "Waiting for new image", "Capturing exposure", "Calibrating camera", "Applying histogram stretch", "Processing image", or "Sending to outputs". |
| Notifications | Bell icon with a badge counting the notifications in the list. Click it to open the notifications list (see below). |
| Main action button | Changes with the app's state (see below). |

### Main Action Button

| Button | When shown | What it does |
|--------|------------|--------------|
| **Connect Camera** | ZWO camera mode with no camera detected, or Alpaca camera mode with no server host set (next release) | ZWO: searches for connected ZWO cameras. Alpaca: runs **Discover** on the [Alpaca Camera](Alpaca-Camera) connection card. |
| **Start Capture** | A camera is available, or directory watch mode is selected | Starts capture or directory watching. |
| **Stop** (red) | While capturing | Stops capture. |

In directory watch mode, **Start Capture** is greyed out until a valid watch folder is set. Hover it to see why: "Set a valid watch directory on the Capture tab".

### Notifications

Click the bell to open a list of recent in-app notifications, newest first. Each entry shows the message and the time it was added (HH:MM:SS in UTC, not your local time), with a coloured bar on the left: accent colour for information, amber for warnings, and red for errors. The list shows up to 30 entries, and the app keeps the most recent 50. Click the bin icon (**Clear all**) to empty the list and reset the badge.

Examples of notifications:

- Capture started or stopped, capture failures, and camera errors
- Camera detection results and USB camera revive attempts
- Web server started, or failed to start
- Timelapse finalizing and saved
- An update is available
- Settings problems found at startup
- Running without Administrator rights (USB camera recovery is limited)
- NINA plugin install/remove results and out-of-date plugin warnings

---

## Status Strip

The band below the app bar shows live observatory status. Tiles that have nothing to show read **Not configured**.

| Tile | Shows |
|------|-------|
| **WEB** | **On** when the web server is running, **Starting…** when it is enabled but not yet running, **Off** when disabled. See [Web Server](Web-Server). |
| **DISCORD** | **On** or **Off**, following the Discord setting on the [Output](Output-Settings) tab. |
| **ROOF** | **Open** (green) or **Closed** (red) from the roof classifier. Turns amber and reads **Open · unreliable** or **Closed · unreliable** when the frame is only sensor noise, with **Too much static** on the Sky tile (new in the next release; see [ML Models](ML-Models#too-much-static)). Needs ML models enabled; see [ML Models](ML-Models). |
| **SKY** | Sky condition from the sky classifier: **Clear** (green), **Partly Cloudy** (amber) or **Overcast** (red). Shows **Roof closed** while the roof is closed, because the camera can't see the sky. Shows **Exposure too short** or **No stars detected** when the frame was judged not to show a night sky (new in the next release; see [When the overlay is drawn](All-Sky-Overlay#when-the-overlay-is-drawn)). Needs ML models enabled for the sky condition; the two gate messages appear without them. |
| **WEATHER** | Temperature, condition, and cloud cover from OpenWeatherMap, e.g. "12.0°C · Clear · 20%". Needs an API key and a location or coordinates in [Settings](Settings). The tile keeps updating while capture is stopped, and dims if the weather data is more than 30 minutes old (for example, an invalid API key or no internet). |
| **SEEING** | Star count and FWHM from star detection, e.g. "412 stars · FWHM 2.3". From the next release the count is taken on the sky disc with a threshold that follows the frame's noise, so it differs from the figure version 3.8.0 showed for the same sky; it is the same count the [imaging conditions](Imaging-Conditions) use. Shows **—** until the first reading arrives, **Roof closed** while the roof is closed, and **—** again while the Sky tile reports **Exposure too short** or **No stars detected**, because star detection is skipped on those frames. |
| **IMAGING** | New in the next release. The [imaging conditions](Imaging-Conditions#the-imaging-tile) verdict NINA reads, for example **OK · 5% cloud**, **Paused · Cloud cover high**, **Paused · No recent frames**, **Paused · Capture stopped**, **Waiting for first frame**, **Recovering**, **Idle** or **Off**. Click it, from any page, to open the [conditions panel](#imaging-conditions-panel) on Live Monitoring. |

Roof, Sky, and Seeing are updated with each processed frame and are dimmed while capture is stopped, so you can tell a live reading from the last known one.

At the right-hand end, the capture/camera pill shows:

| State | Display |
|-------|---------|
| Capturing | Green **CAPTURE** pill with "Capturing · frame N", counting frames captured since the app started. The count goes up when a frame is captured, before it has been processed. |
| Idle | **CAMERA** "Connected · idle" |
| Idle, Alpaca camera not yet reached | **CAMERA** "Alpaca · not connected": in [Alpaca Camera](Alpaca-Camera) mode, shown until a **Test Connection** passes or capture runs against the current host, port and device. **Start Capture** is still available. New in the next release. |
| Capturing, camera recovering | Amber **CAPTURE** pill with "Reconnecting to camera…" while a reconnect runs, or "Camera lost · retrying" while it waits for the next attempt. ZWO and Alpaca cameras alike. New in the next release. |
| Starting, no camera open yet | Amber **CAPTURE** pill with "Connecting to camera…" while the camera is being opened, or "Camera not connected · retrying" while a failed start waits for its next attempt. New in the next release — version 3.8.0 and earlier show "Capturing · frame 0" here. |
| Capturing, Alpaca camera reconnected | Amber **CAPTURE** pill with "Reconnected · waiting for a frame" after a reconnect, until the next frame arrives, or "Camera not finishing exposures" while the camera answers but its exposures never finish (see [Alpaca Camera](Alpaca-Camera#when-the-camera-answers-but-exposures-never-finish)). New in the next release. |
| No camera | Red **CAMERA** "Disconnected" (or "Camera error" after a camera failure) |

### On a Narrow Window

> **New in the next release** — not available in version 3.8.0 or earlier.

When the window is too narrow for every tile at full width, the strip makes room in this order, and changes nothing while everything fits:

1. Tiles fold to just their icon, one at a time: first ROOF, SKY and WEATHER while they only say **Not configured**, then WEB, DISCORD, WEATHER and SEEING.
2. If that is still not enough, the remaining values are shortened at a word boundary with "…" (never in the middle of a word): ROOF, SKY and the camera pill first, a word at a time in turn, and IMAGING last.

ROOF and SKY never fold while they show a reading, and IMAGING never folds. Hover a folded or shortened tile to see its full value at the top of its tooltip. Widening the window brings the full layout back.

---

## Imaging Conditions Panel

> **New in the next release** — not available in version 3.8.0 or earlier.

Beside the preview on the Live Monitoring page: the imaging-conditions verdict in one sentence, the latest star, cloud and FWHM figures, when NINA last asked for the verdict, a chart of the star count over the last few hours with the not-OK stretches shaded, the recent pauses and resumes, and how far Sentinel has learned your clear sky. Clicking the **IMAGING** tile from any page opens it. See [Imaging Conditions](Imaging-Conditions#the-conditions-panel-on-live-monitoring) for each part.

---

## Preview

The **Preview** card shows the most recently processed frame, scaled to fit while keeping its aspect ratio, with your overlays drawn on it. Depending on your [All-Sky Overlay](All-Sky-Overlay) settings, the all-sky overlay can appear in the preview without being added to saved or published images. If you crop your outputs with **Output Framing** on the [Image Processing](Image-Processing#output-framing) tab, the preview shows the cropped image.

### Exposure Progress

During each exposure, a thin progress bar appears under the **Preview** heading, and a countdown at the top right shows the time remaining (in milliseconds, seconds, or minutes).

### Zoom and Pan

- **Scroll the mouse wheel** over the image to zoom in or out, centred on the cursor, up to 8×.
- **Click and drag** to pan while zoomed in.
- **Double-click** to return to the full view.

Zoom and pan are for inspection only and don't change the output. The zoom level is kept as new frames arrive, so you can watch one area of the sky.

### Preview Messages

When there is no live frame, a message is shown over the preview:

- **No camera connected**: "Connect a camera, or choose a directory to watch for incoming frames." (Version 3.8.0 and earlier read "Connect a ZWO ASI camera, ...".)
- **Capture stopped**: the last frame stays on screen with "Showing last frame" and its capture time.

The message clears as soon as a new frame arrives.

---

## Histogram

The **Histogram** card plots the red, green, and blue channels of the latest frame, measured before the stretch is applied, so it reflects what the camera actually recorded.

In camera mode (ZWO, or Alpaca from the next release) with auto-exposure turned on, two extra markers are drawn:

| Marker | Meaning |
|--------|---------|
| Yellow dashed line labelled **Target: N** | The auto-exposure target brightness (0-255 scale). |
| Red dashed line labelled **Clip** | The clipping threshold at 245. Data piling up to the right of this line is close to saturation. |

See [Auto Exposure](Auto-Exposure) for how these values are used.

---

## Recent Activity

The **Recent Activity** card is a short, scrolling feed of application messages, always following the newest. It keeps the last 100 messages and leaves out DEBUG messages so that important events stay visible. For the full log with filtering and search, use the [Logs](Logs) tab.

### Performance Line

Below the activity feed, a line shows processing performance:

```
Proc: 0.30s  |  Mem: 245 MB  |  Disk: 280.9 GB free
```

| Metric | Description |
|--------|-------------|
| Proc | Time taken to process the most recent frame. Updated with each frame. |
| Mem | Memory used by PFR Sentinel. Updated every 5 seconds. |
| Disk | Free space on the drive holding the output directory. Updated every 5 seconds. |

---

## Telemetry Bar

The thin bar along the bottom of the window shows technical details of the latest frame:

| Field | Description |
|-------|-------------|
| DISK | Free space on the drive holding the output directory, refreshed about every 10 seconds. |
| EXP | Exposure time of the latest frame, e.g. "7.91s" or "250ms". |
| GAIN | Camera gain of the latest frame. |
| SENSOR | Camera sensor temperature. |
| LAST CAPTURE | Capture time (HH:MM:SS) of the latest frame. |
| Version | The app version, at the far right. |

EXP, GAIN, and SENSOR show "—" when capture is stopped. With no camera connected, LAST CAPTURE is cleared as well.

---

## Navigation Rail

The rail on the left lists the app's pages in four groups, with **Logs** and **Settings** at the bottom:

| Group | Pages |
|-------|-------|
| **MONITOR** | [Live Monitoring](Live-Monitoring), [Meteor Tracker](Meteor-Detection) |
| **IMAGE** | [Capture](Capture-Settings), [Image Processing](Image-Processing), [Overlays](Overlay-Settings), [All-Sky](All-Sky-Overlay) |
| **PUBLISH** | [Output](Output-Settings), [Timelapse](Timelapse), [Library](Image-Library) |
| **AUTOMATION** | [NINA & ASCOM](NINA-and-ASCOM) (new in the next release) |
| (bottom) | [Logs](Logs), [Settings](Settings) |

The selected page is highlighted in the accent colour. Click the menu icon at the top of the rail to collapse it to icons only, or expand it again.

Badges on the rail:

- **Meteor Tracker**: an amber **BETA** label.
- **Timelapse**: a dot while a timelapse is recording.
- **Settings**: a **!** badge when an update is available, cleared when you open Settings.

When the rail is collapsed, badges shrink to a small dot on the icon.
