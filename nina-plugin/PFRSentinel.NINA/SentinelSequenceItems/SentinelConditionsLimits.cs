#nullable enable
using PFRSentinel.Nina.Client;
using System;
using System.Collections.Generic;
using System.Globalization;

namespace PFRSentinel.NINA.SentinelSequenceItems {

    /// <summary>
    /// The operator's own limits, judged over Sentinel's run of recent frames.
    /// </summary>
    /// <remarks>
    /// <para>
    /// Sentinel's verdict needs <c>bad_frames</c> bad frames in a row to pause and
    /// <c>good_frames</c> good ones to resume. These limits used to read the latest frame
    /// alone, so one soft frame paused a sequence Sentinel itself rode out: on
    /// 2026-11-29 a single FWHM reading 33 % over the night median paused NINA and read
    /// OK fifteen seconds later. They now use the same two counts, on the frames
    /// Sentinel sends in <c>recent_frames</c>:
    /// </para>
    /// <list type="bullet">
    /// <item><description>Not paused: a limit is a reason once the newest <c>bad_frames</c> frames all cross it. Fewer is a note.</description></item>
    /// <item><description>Paused: a limit stays a reason while the latest frame crosses it, and until the newest <c>good_frames</c> frames are all inside it.</description></item>
    /// </list>
    /// <para>
    /// A frame with no measurement is never a crossed frame, and a Sentinel that sends no
    /// frame list is judged on its one frame, as before. The Moon-separation limit is
    /// geometry, not a noisy measurement, so it is read once from the current answer.
    /// Pure and NINA-free.
    /// </para>
    /// </remarks>
    internal static class SentinelConditionsLimits {

        /// <summary>Adds a reason for each limit that holds imaging back, and a note for each that could not be used.</summary>
        public static void Apply(SentinelConditions c, SentinelConditionsThresholds t, bool paused, List<string> reasons, List<string> notes) {
            var run = new Run(c.FramesForLimits, c.PauseAfterFrames, c.ResumeAfterFrames, paused, reasons, notes);

            if (t.RequireRoofOpen && !Contains(c, SentinelConditionReasons.RoofNotOpen)) {
                run.Judge(
                    "the roof",
                    f => !f.RoofIsOpen,
                    f => $"the roof reads {f.RoofState ?? "Unknown"}, and this item requires Open",
                    unmeasured: null);
            }

            bool learning = c.BaselineLearning;
            if (learning && (t.MinStarRatio is not null || t.MaxCloudCoverPct is not null)) {
                notes.Add(SentinelConditionsText.Learning(c.BaselineStatus!));
            }

            if (!learning) {
                if (t.MinStarRatio is double minRatio) {
                    run.Judge(
                        "star ratio",
                        f => f.StarRatio is double v ? v < minRatio : null,
                        f => $"star ratio {N(f.StarRatio, "0.00")}× is below your {N(minRatio, "0.00")}×",
                        "star ratio not measured; your limit is not used");
                }

                if (t.MaxCloudCoverPct is double maxCloud) {
                    run.Judge(
                        "cloud cover",
                        f => f.CloudCoverPct is double v ? v > maxCloud : null,
                        f => $"cloud cover {N(f.CloudCoverPct, "0")}% is above your {N(maxCloud, "0")}%",
                        $"cloud cover not measured; your {N(maxCloud, "0")}% limit is not used");
                }
            }

            if (t.MaxFwhmArcsec is double maxArcsec) {
                run.Judge(
                    "FWHM",
                    f => f.FwhmArcsec is double v ? v > maxArcsec : null,
                    f => $"FWHM {N(f.FwhmArcsec, "0.0")}″ is above your {N(maxArcsec, "0.0")}″",
                    $"FWHM not measured; your {N(maxArcsec, "0.0")}″ limit is not used");
            }

            if (t.MaxFwhmPx is double maxPx) {
                run.Judge(
                    "FWHM",
                    f => f.FwhmPx is double v ? v > maxPx : null,
                    f => $"FWHM {N(f.FwhmPx, "0.0")} px is above your {N(maxPx, "0.0")} px",
                    $"FWHM not measured; your {N(maxPx, "0.0")} px limit is not used");
            }

            if (t.MaxStarDropPct is double drop) {
                run.Judge(
                    "star count",
                    f => f.StarChangePct is double v ? v <= -drop : null,
                    f => $"star count {SentinelConditionsText.SignedPct(f.StarChangePct ?? 0.0)} against recent frames, beyond your −{N(drop, "0")}% limit",
                    "star count change not measured; your drop limit is not used");
            }

            if (t.MaxFwhmRisePct is double rise) {
                run.Judge(
                    "FWHM",
                    f => f.FwhmChangePct is double v ? v >= rise : null,
                    f => $"FWHM {SentinelConditionsText.SignedPct(f.FwhmChangePct ?? 0.0)} against the night median, beyond your +{N(rise, "0")}% limit",
                    "FWHM change not measured; your rise limit is not used");
            }

            MoonSeparation(c, t, reasons, notes);
        }

        private static void MoonSeparation(SentinelConditions c, SentinelConditionsThresholds t, List<string> reasons, List<string> notes) {
            // Moon down: nothing to keep away from, so nothing is said either.
            if (t.MinMoonSeparationDeg is not double minSeparation || c.Moon.Up == false) {
                return;
            }

            if (c.Moon.Up is null) {
                notes.Add("Sentinel does not know whether the Moon is up; your Moon separation limit is not used");
            } else if (c.Target?.MoonSeparationDeg is double separation) {
                if (separation < minSeparation) {
                    reasons.Add($"the target is {N(separation, "0")}° from the Moon, closer than your {N(minSeparation, "0")}°");
                }
            } else {
                notes.Add("target to Moon distance not known; your Moon separation limit is not used");
            }
        }

        private static bool Contains(SentinelConditions c, string code) {
            foreach (string reason in c.Reasons) {
                if (reason == code) {
                    return true;
                }
            }

            return false;
        }

        private static string N(double? value, string format) => (value ?? 0.0).ToString(format, CultureInfo.CurrentCulture);

        /// <summary>One evaluation's frames, counts and output lists.</summary>
        private readonly struct Run {

            private readonly IReadOnlyList<SentinelConditionsFrame> frames;
            private readonly int pauseAfter;
            private readonly int resumeAfter;
            private readonly bool paused;
            private readonly List<string> reasons;
            private readonly List<string> notes;

            public Run(IReadOnlyList<SentinelConditionsFrame> frames, int pauseAfter, int resumeAfter, bool paused, List<string> reasons, List<string> notes) {
                this.frames = frames;
                this.pauseAfter = pauseAfter;
                this.resumeAfter = resumeAfter;
                this.paused = paused;
                this.reasons = reasons;
                this.notes = notes;
            }

            /// <param name="what">The quantity, for "… back inside your limit".</param>
            /// <param name="crossed">True when a frame crosses the limit, null when it has no measurement.</param>
            /// <param name="crossedText">The reason, for a frame that crosses it.</param>
            /// <param name="unmeasured">The note when the latest frame has no measurement; null for a limit that always has one.</param>
            public void Judge(string what, Func<SentinelConditionsFrame, bool?> crossed, Func<SentinelConditionsFrame, string> crossedText, string? unmeasured) {
                int last = frames.Count - 1;
                SentinelConditionsFrame latest = frames[last];
                if (unmeasured is not null && crossed(latest) is null) {
                    notes.Add(unmeasured);
                }

                int crossedRun = 0;
                for (int i = last; i >= 0 && crossed(frames[i]) == true; i--) {
                    crossedRun++;
                }

                if (!paused) {
                    if (crossedRun >= pauseAfter) {
                        reasons.Add(crossedText(latest));
                    } else if (crossedRun > 0) {
                        notes.Add($"{crossedText(latest)} ({crossedRun} of {pauseAfter} frames in a row before it pauses)");
                    }

                    return;
                }

                if (crossedRun > 0) {
                    reasons.Add(crossedText(latest));
                    return;
                }

                int window = Math.Min(resumeAfter, frames.Count);
                for (int inside = 0; inside < window; inside++) {
                    if (crossed(frames[last - inside]) == true) {
                        reasons.Add($"{what} is back inside your limit ({inside} of {resumeAfter} frames in a row before resuming)");
                        return;
                    }
                }
            }
        }
    }
}
