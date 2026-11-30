# NINA Plugin — C# / WPF Rules

`nina-plugin/PFRSentinel.NINA/` is the only non-Python code in this repo: a NINA
plugin (.NET 8 + WPF) that surfaces the pier camera inside NINA and drives
capture through Sentinel's HTTP control API.

**Most of this repo's conventions do not apply here, and most of its tooling
cannot see it.** Read this before editing anything under `nina-plugin/`.

## Build and deploy

```powershell
cd nina-plugin\PFRSentinel.NINA
dotnet build -c Release          # also deploys, see below
```

- Requires the **.NET 8 SDK**. .NET 8 reaches end-of-support **10 Nov 2026**, so
  a TFM migration is a scheduled item, not a surprise.
- `NINA.Plugin` is pinned to **3.2.0.9001**. Treat a NINA major/minor bump as
  planned maintenance — the plugin API moves between versions.
- The build's PostBuild target copies the DLL to
  `%LOCALAPPDATA%\NINA\Plugins\3.0.0\PFRSentinel.NINA\`.
- **NINA holds an open handle on a loaded plugin DLL.** Close NINA before
  building, or the deploy fails. It fails *loudly* by design — the stock
  template used `xcopy /c` ("continue on error"), which reported success while
  NINA kept running the previous build. Never reintroduce that.
- For a packaging build with NINA open, redirect the copy:
  `dotnet build -c Release -p:LOCALAPPDATA=<temp>`.

## The version folder is not NINA's version

Plugins load from `%LOCALAPPDATA%\NINA\Plugins\<PluginMinimumApplicationVersion>\`
— the plugin *compatibility baseline*, not NINA's own version. Verified: NINA
3.2.0.9001 loads from `Plugins\3.0.0\`. Reading `NINA.exe`'s FileVersion targets
a folder NINA never reads, and fails silently.

`services/nina_plugin_install.py` resolves it by enumerating the existing folders
and taking the highest. Keep both in step.

## Names that can never change

Saved sequences serialise fully-qualified type names, so renaming breaks users'
existing sequences:

- assembly / root namespace `PFRSentinel.NINA`
- `[Guid("e2e840b9-b5e2-4f67-8699-0173b5f9dc0a")]` on the plugin class
- `PFRSentinel.NINA.SentinelSequenceItems.{Start,Stop}SentinelCapture`

## Silent failure modes — the ones that cost the most time

- **MEF drops a broken export without any error.** If the plugin loads but a
  panel or instruction never appears, the constructor threw. Most often a
  mismatched `x:Key`, `x:Class`, or pack URI. `%LOCALAPPDATA%\NINA\Logs\` names
  the failing type.
- **DataTemplate keys are conventions**: `<FullyQualifiedTypeName>_Dockable`,
  `<AssemblyTitle>_Options`, `<TypeName>_Mini`. A typo is a silent no-show.
- **No `StaticResource` lookups inside a DataTemplate.** A missing key throws at
  load and manifests as the panel never appearing. Hand resolved values from the
  view model instead.
- **Resource dictionaries from every plugin are merged into one scope**, so keys
  must be plugin-prefixed or they collide across plugins.
- **A `CheckBox`'s `Content` is not shown.** NINA's theme draws a CheckBox as an
  ON / OFF toggle with no text, so a switch labelled only by `Content` reaches the
  user as an anonymous toggle (a tester's trigger showed "OFF ON ON … ON" with no
  names, 2026-11-30). Put a `TextBlock` beside every CheckBox, in a `StackPanel`
  that carries the tooltip.
- `Clone()` must copy every `[JsonProperty]`. The sequencer clones on drop, so a
  missed field works when built and loses its value on save/reload.
- `IValidatable` is `NINA.Sequencer.Validations`, `Issues` is get-only, and
  `SequenceItem` does **not** implement it — declare it explicitly. Implement
  `Issues` with a *notifying* setter; a plain auto-property never reaches the UI
  when NINA's background validation timer updates it.
- `Validate()` runs on a periodic timer for every item. It must not make
  requests, must not block, and must not throw.

## Triggers, waiting and the mount

- **NINA runs triggers between instructions, one at a time.** A trigger that waits in
  `Execute` holds back every other trigger, the meridian flip included. On 2026-11-29
  a 27-minute pause started 16 minutes before the flip was due: the mount ran to its
  limit, stopped tracking, and the sequence exposed untracked for 4.5 hours.
- **A failed trigger does not stop the next instruction.** `SequenceTrigger.Run`
  catches `SequenceEntityFailedException`, marks the trigger failed and raises the
  failure event; the sequencer then runs the exposure anyway. Throwing is a report,
  never a guard - anything the exposure needs must be in place before the throw.
- Mount handling lives in `SentinelMountPause` and is opt-in (`ManageMount`). It may
  stop guiding and tracking and, on resume, slew / centre / guide. It must never park
  or unpark, and must leave a mount it did not stop alone.
- The operator's limits are judged in `SentinelConditionsLimits` over Sentinel's
  `recent_frames` with Sentinel's own `hysteresis` counts, never on one frame. Don't
  add a plugin-side frame count: the two must move together.

## Checking C# without Windows

A Linux .NET SDK has no WPF build targets, so `dotnet build` of the plugin fails there
(`Microsoft.NET.Sdk.WindowsDesktop.targets` not found). The C# can still be
type-checked against the real NINA assemblies: a scratch project outside the repo
with `<EnableDefaultCompileItems>false`, a `PackageReference` to `NINA.Plugin`, plain
`<Reference>`s to the `ref/net8.0` DLLs from the `Microsoft.WindowsDesktop.App.Ref`
NuGet package, and `<Compile Include>` of every `.cs` except `*.xaml.cs`. The pure
files (`Client/SentinelConditions*.cs`, the evaluator, limits, text, wait) also run
there from a console `Main`, fed `/conditions` JSON produced by the Python feed.
XAML is not compiled this way - only the Windows CI build does that.

## Talking to Sentinel

- The client reads `%LOCALAPPDATA%\PFRSentinel\config.json` directly for
  host/port/token — the same zero-config pairing the PowerShell helper uses. No
  sidecar file.
- Never use `EnsureSuccessStatusCode()`: 500/504 bodies carry the real cause.
- `503` has two meanings, separated only by the `code` field:
  `control_disabled` vs `control_unavailable`. They need opposite operator advice.
- Sentinel's ETag is an **unquoted MD5 hex digest** — not a valid entity tag.
  `EntityTagHeaderValue` rejects it and `Headers.ETag` returns null. Use
  `TryAddWithoutValidation` / `TryGetValues`. Getting this wrong fails silently:
  the 304 never fires and every poll re-downloads the frame.
- `HttpClient.Timeout` defaults to 100s but the server's `timeout` goes to 300.
- Cancelling a control request does **not** un-start capture — Sentinel has
  already executed the command by the time the socket can be aborted.
- Never log or display the token.

## Tooling coverage

The file-size hook covers `.cs`/`.xaml` (same 600 target / 750 hard cap). Nothing
else does: there is **no C# test suite, no linting, and pytest cannot see any of
this**. Verify changes by building and by exercising against a live Sentinel —
`scripts/nina/` and the plan's harness pattern show how to stand one up.
