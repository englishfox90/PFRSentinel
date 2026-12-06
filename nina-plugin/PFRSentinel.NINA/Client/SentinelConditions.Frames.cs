#nullable enable
using System;
using System.Collections.Generic;
using System.Text.Json;

namespace PFRSentinel.Nina.Client;

/// <summary>
/// One judged frame's measurements, from <c>recent_frames</c> of <c>GET /conditions</c>.
/// </summary>
/// <remarks>
/// Only what an operator's limit can be set on. Every field is null when Sentinel did not
/// measure it on that frame; a null is never a crossed limit.
/// </remarks>
public sealed class SentinelConditionsFrame
{
    /// <summary>Roof reading on this frame, e.g. <c>Open</c>, or null.</summary>
    public string? RoofState { get; init; }

    /// <summary>Estimated cloud cover, percent, or null.</summary>
    public double? CloudCoverPct { get; init; }

    /// <summary>Star count / clear-sky baseline, or null.</summary>
    public double? StarRatio { get; init; }

    /// <summary>Signed % change in star count against the recent frames, or null.</summary>
    public double? StarChangePct { get; init; }

    /// <summary>FWHM in pier-camera pixels, or null.</summary>
    public double? FwhmPx { get; init; }

    /// <summary>FWHM in arcseconds, or null.</summary>
    public double? FwhmArcsec { get; init; }

    /// <summary>Signed % change in FWHM against the night median, or null.</summary>
    public double? FwhmChangePct { get; init; }

    /// <summary>Whether the roof read Open on this frame, ignoring case.</summary>
    public bool RoofIsOpen => string.Equals(RoofState, "Open", StringComparison.OrdinalIgnoreCase);
}

public sealed partial class SentinelConditions
{
    /// <summary>
    /// Sentinel's own frame counts when it sends none: its Balanced preset. Only used
    /// beside a <c>recent_frames</c> list, so an older Sentinel never reaches it.
    /// </summary>
    private const int DefaultFrameRun = 3;

    /// <summary>
    /// The last few judged frames, oldest first, the newest being the frame this answer
    /// describes. Empty on a Sentinel that predates the list, and until it has judged one.
    /// </summary>
    public IReadOnlyList<SentinelConditionsFrame> RecentFrames { get; init; } = Array.Empty<SentinelConditionsFrame>();

    /// <summary>Bad frames in a row before Sentinel's own verdict turns false, or null.</summary>
    public int? BadFrames { get; init; }

    /// <summary>Good frames in a row before it turns true again, or null.</summary>
    public int? GoodFrames { get; init; }

    /// <summary>
    /// The frames an operator's limit is judged on: Sentinel's list, or - from a Sentinel
    /// that sends none - the one frame this answer describes.
    /// </summary>
    public IReadOnlyList<SentinelConditionsFrame> FramesForLimits =>
        RecentFrames.Count > 0
            ? RecentFrames
            : new[]
            {
                new SentinelConditionsFrame
                {
                    RoofState = Roof.State,
                    CloudCoverPct = CloudCoverPct,
                    StarRatio = Stars.Ratio,
                    StarChangePct = Stars.ChangePct,
                    FwhmPx = Fwhm.Px,
                    FwhmArcsec = Fwhm.Arcsec,
                    FwhmChangePct = Fwhm.ChangePct,
                },
            };

    /// <summary>
    /// Frames in a row a limit must be crossed on before it pauses: Sentinel's own
    /// "pause after", so the operator's limits and Sentinel's verdict move alike. 1 from
    /// a Sentinel that sends no frame list - there is then only one frame to judge.
    /// </summary>
    public int PauseAfterFrames => RecentFrames.Count > 0 ? Math.Max(1, BadFrames ?? DefaultFrameRun) : 1;

    /// <summary>Frames in a row a limit must hold on before a pause it caused ends.</summary>
    public int ResumeAfterFrames => RecentFrames.Count > 0 ? Math.Max(1, GoodFrames ?? DefaultFrameRun) : 1;

    private static int? FrameCount(JsonElement root, string name) =>
        Integer(Child(root, "hysteresis"), name) is int count && count > 0 ? count : null;

    private static IReadOnlyList<SentinelConditionsFrame> Frames(JsonElement root)
    {
        if (!TryGet(root, "recent_frames", out JsonElement value) || value.ValueKind != JsonValueKind.Array)
        {
            return Array.Empty<SentinelConditionsFrame>();
        }

        var list = new List<SentinelConditionsFrame>();
        foreach (JsonElement item in value.EnumerateArray())
        {
            if (item.ValueKind != JsonValueKind.Object)
            {
                continue;
            }

            list.Add(new SentinelConditionsFrame
            {
                RoofState = Text(item, "roof_state"),
                CloudCoverPct = Number(item, "cloud_cover_pct"),
                StarRatio = Number(item, "star_ratio"),
                StarChangePct = Number(item, "star_change_pct"),
                FwhmPx = Number(item, "fwhm_px"),
                FwhmArcsec = Number(item, "fwhm_arcsec"),
                FwhmChangePct = Number(item, "fwhm_change_pct"),
            });
        }

        return list;
    }
}
