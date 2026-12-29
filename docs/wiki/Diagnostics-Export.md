# Diagnostics Export

> **New in the next release** — not available in version 3.7.6 or earlier.

**Export Diagnostics** gathers everything needed to investigate a problem into a single ZIP file that you can attach to a GitHub issue: recent logs, your settings with secrets and location removed, the all-sky calibration, and a raw frame showing what the camera actually saw. It is available in every build of PFR Sentinel; it is not a developer-only feature.

---

## Creating a Bundle

1. Open the [Logs](Logs) tab.
2. If you are reporting an image problem in camera mode (ZWO, or Alpaca from the next release), leave capture running so the bundle can include a fresh frame.
3. Click **Export Diagnostics**.

While the export runs, the button reads **Exporting…** and a status line below the controls shows progress:

- "Preparing diagnostics bundle…"
- "Capturing a fresh raw frame (up to N s)…" (only when the camera is capturing)
- "Saving raw frame…"
- "Writing diagnostics bundle…"

When it finishes, the status line shows "Diagnostics bundle saved:" followed by the file path, a **Diagnostics bundle ready** message appears at the top of the window, and File Explorer opens on the folder containing the ZIP. If the export fails, a **Diagnostics export failed** message shows the reason.

The export runs in the background, so capture and the rest of the app keep working while it runs.

### Where the ZIP Is Saved

```
%LOCALAPPDATA%\PFRSentinel\diagnostics\PFRSentinel_diagnostics_YYYYMMDD_HHMMSS.zip
```

Each export creates a new file, named with the date and time it was made. Old bundles are not deleted automatically.

---

## The Fresh Raw Frame

When a ZWO camera is capturing, the export asks the camera to take its next frame straight away instead of waiting out the normal capture interval, then waits for that frame to arrive. It never cuts short an exposure that is already in progress, so the wait depends on your exposure time: up to twice the exposure plus 30 seconds, but never less than 45 seconds or more than 10 minutes.

If no new frame arrives in time, or capture stops while waiting, the last frame already captured is used instead and the bundle's summary says so.

If capture is not running, the most recent frame captured since the app was started is used. If there has not been one, the bundle is still created without a frame; start capture and export again to include one.

---

## What's in the ZIP

| File | Contents |
|------|----------|
| `logs/` | Application log files changed in the last 3 days (see [Logs](Logs)). |
| `config.redacted.json` | All of your settings, with sensitive values replaced by `<redacted>` (see below). |
| `frames/raw_..._bayer.npy` or `frames/raw_..._bayer.fits` | ZWO camera mode only. The raw sensor data exactly as read from the camera: not debayered, stretched, or scaled. |
| `frames/raw_..._unprocessed.png` | ZWO camera mode: the full frame after debayering and white balance, but before stretch, resize, cropping, and overlays. Directory watch mode: the last full frame after auto-stretch, but before resize, cropping, and overlays (there is no raw sensor data in watch mode). |
| `frames/raw_..._metadata.json` | The frame's metadata: exposure, gain, temperature, image statistics, white balance settings, and similar values. |
| `frames/latest_output.jpg` (or `.png`) | The most recent finished output image, i.e. the image you may be reporting a problem with. If **Output Framing** is on, this is the cropped image. |
| `allsky/allsky_calibration.json` | Your current all-sky lens calibration, if one exists. |
| `allsky/allsky_calibration.previous.json` | The previous calibration kept as a backup, if one exists. |
| `allsky/allsky_calibration.guided.json` | Your newest Guided Calibration, kept apart from the automatic updates, if one exists (see [All-Sky Overlay](All-Sky-Overlay#backup-of-the-previous-calibration)). *Added in version v3.7.9.* |
| `allsky/calibration_history/cal_....json` | Every calibration that has been in use, with when and why it was saved and the one it replaced (see [All-Sky Overlay](All-Sky-Overlay#calibration-history)). A few kilobytes each, at most 40. *Added in version v3.7.9.* |
| `allsky/custom_...` | A custom calibration file, if your all-sky settings point to one outside the usual location. |
| `allsky/buffer_....json` | The newest **calibration buffer dump**, if one exists: the star positions automatic calibration has been working from, with the time of each frame and the site coordinates rounded to about a kilometre. No images. Written when automatic re-calibration gives up, and by **Dump calibration buffer** on the All-Sky card (see [All-Sky Overlay](All-Sky-Overlay#dump-calibration-buffer)). *New in the next release — not available in version 3.7.7 or earlier.* |
| `memory/frames.csv` | Camera capture only (Directory Watch frames are not recorded yet). One row for each of the last 200 frames processed, including frames processed again after a settings change: when it finished, how long processing took, and the app's private memory before the frame, at its highest while the frame was processed, just after, and after freed memory was handed back. Shows how far each frame lifts memory and whether it comes back down. *New in the next release — not available in version 3.8.0 or earlier.* |
| `memory/samples.csv` | The memory and CPU figures behind the [resource lines](Logs#resource-lines), every 5 minutes and at capture start and stop, for up to the last 48 hours the app has been running. *New in the next release — not available in version 3.8.0 or earlier.* |
| `memory/now.json` | Memory at the moment of the export, the computer's installed RAM, its operating system, a summary of the frames above (highest memory, typical and largest lift per frame, typical amount still held afterwards), on Windows how many threads the math library was limited to (`openblas_threads`), and on a Mac whether the app started with its memory setting for large images. (On a Mac the app restarts itself once as it opens so that memory freed after each frame is handed back to macOS; setting the environment variable `PFR_MALLOC_LARGE_CACHE=1` turns this off.) *New in the next release — not available in version 3.8.0 or earlier.* |
| `summary.json` | App version, Windows version, capture mode, whether capture or directory watching was running, the selected camera name, the live camera settings (exposure, gain, offset, auto-exposure, maximum exposure, target brightness, capture interval, RAW16, Bayer pattern, white balance), notes explaining anything that was skipped, and a list of included and missing files. It also carries `resources`: the latest memory and CPU figures from the [resource line](Logs#resource-lines). *Added in version v3.7.9.* From the next release it also names the camera source (`zwo` or `alpaca`), and for a running [Alpaca camera](Alpaca-Camera) adds the driver, interface version, sensor type, MaxADU and bit depth, Bayer pattern, image format, and the last image download's size, time and speed. The Alpaca server address and the camera's unique ID are not included. |

Items that don't exist on your system (for example, no all-sky calibration) are simply left out and listed as missing in `summary.json`.

### Size limit

> **New in the next release** — not available in version 3.8.0 or earlier.

GitHub does not accept a ZIP larger than 25 MB, so the bundle is kept under 24 MB. Logs and settings always go in. The other files are added smallest first, and a file that would take the ZIP past the limit (usually the raw frame or the unprocessed PNG from a high-resolution camera) is left out. `summary.json` lists anything left out under `left_out_for_size`, and the [Logs](Logs) tab shows a warning naming the files.

---

## What Is Redacted

Before your settings are written to `config.redacted.json`, any setting whose name contains one of the following is replaced with `<redacted>`:

| Kind | Setting names containing |
|------|--------------------------|
| Secrets | `token`, `secret`, `password`, `api_key`, `apikey`, `client_secrets` |
| Webhooks and addresses | `webhook`, `url` |
| Location | `latitude`, `longitude`, `location`, `elevation` |
| Identifiers | `distinct_id` (the anonymous analytics ID), `serial` |
| Alpaca camera | The server address (`alpaca_camera.host`, unless it is this computer: `localhost` or `127.0.0.1`), the camera's unique ID (`alpaca_camera.unique_id`), and the unique ID in the names of Alpaca camera profiles. New in the next release. |

This covers, for example, your Discord webhook, OpenWeatherMap API key, web server control token, notification webhook URLs and secrets, and your observatory coordinates.

Settings that are empty stay empty, so it is still possible to tell "not configured" apart from "configured but hidden".

### What Is Not Redacted

Check the ZIP before sharing it publicly. The following are included as they are:

- **Log files.** Redaction applies to the settings file only. Logs are copied unchanged and can contain anything the app logged, such as folder paths, camera names, and web addresses. Your observatory coordinates, weather city name, and OpenWeatherMap API key are not written to the log, so they don't appear there. (Version 3.7.6 and earlier did log the coordinates and city, and could log the API key in weather error messages; those older logs are in a different folder and are not included in the bundle, but check them before sharing them any other way. See [Logs](Logs#log-files-on-disk).)
- **File and folder paths** in settings and logs. These often include your Windows user name (for example `C:\Users\YourName\...`).
- **Camera name** and camera settings in `summary.json`.
- **Alpaca server address in the logs.** From the next release, connection lines in the log name the [Alpaca camera](Alpaca-Camera)'s server address and port, and sometimes its unique ID. Only the settings file hides them.
- **Images.** The raw frame and latest output show whatever the camera sees, including any text overlays such as the date, time, or weather.
- **Approximate site coordinates** in the calibration buffer dump, rounded to two decimal places (about a kilometre). Replaying a calibration needs to know where the sky was seen from; the exact coordinates in your settings stay redacted.

---

## Attaching the Bundle to a GitHub Issue

1. Open the ZIP and check its contents, especially the log files.
2. Go to the [PFR Sentinel issues page](https://github.com/englishfox90/PFRSentinel/issues) and click **New issue**, then choose **Bug report**.
3. Fill in the version (shown in the window title and in [Settings](Settings)), capture mode, and a description of the problem.
4. Drag the ZIP file from File Explorer into the **What happened?** box, or into a comment on the issue after it has been created. GitHub uploads it and inserts a link.
5. Submit the issue.

In version 3.8.0 and earlier the ZIP can be too large for GitHub to accept (over 25 MB), usually because of the raw frame from a high-resolution camera. Open the ZIP, take out the `logs` folder, `summary.json` and `config.redacted.json`, zip those and attach that instead. From the next release the bundle stays under the limit on its own (see [Size limit](#size-limit)).
