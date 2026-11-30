#nullable enable
using NINA.Astrometry;
using NINA.Core.Model;
using NINA.Core.Utility;
using NINA.Core.Utility.WindowService;
using NINA.Equipment.Interfaces;
using NINA.Equipment.Interfaces.Mediator;
using NINA.PlateSolving;
using NINA.Profile.Interfaces;
using NINA.Sequencer.Container;
using NINA.Sequencer.SequenceItem.Platesolving;
using NINA.Sequencer.Utility;
using NINA.WPF.Base.Interfaces.Mediator;
using System;
using System.Threading;
using System.Threading.Tasks;

namespace PFRSentinel.NINA.SentinelSequenceItems {

    /// <summary>What <see cref="SentinelMountPause.HoldAsync"/> did, so the resume undoes exactly that.</summary>
    internal sealed class SentinelMountHold {

        /// <summary>Whether this pause switched tracking off.</summary>
        public bool StoppedTracking { get; init; }

        /// <summary>Whether this pause stopped guiding.</summary>
        public bool StoppedGuiding { get; init; }

        /// <summary>Where the mount pointed when tracking was stopped; the fallback when the sequence has no target.</summary>
        public Coordinates? Position { get; init; }
    }

    /// <summary>
    /// The opt-in mount handling of a long pause: stop guiding and tracking while the sky
    /// is bad, and put the mount back on the target before imaging resumes.
    /// </summary>
    /// <remarks>
    /// <para>
    /// Why it exists: the trigger used to only wait. A mount left tracking through a long
    /// pause runs into the meridian - NINA evaluates triggers between instructions, so its
    /// meridian-flip trigger cannot run while this one is waiting. On 2026-11-29 a 27
    /// minute pause began 16 minutes before the flip was due; the mount reached its limit
    /// and stopped tracking, and the sequence then exposed for four and a half hours
    /// on a mount that was not tracking.
    /// </para>
    /// <para>
    /// Stopping tracking is the only thing done to the mount while the sky is bad, and it
    /// is the safe direction. Nothing is parked, unparked or closed: a mount found parked
    /// at the resume was parked by something else, and is left alone. The resume slews
    /// back to the sequence's target and plate-solves with NINA's own Centre instruction
    /// - a slew to coordinates puts the mount on the correct side of the pier, which is
    /// the flip the pause held back.
    /// </para>
    /// </remarks>
    internal sealed class SentinelMountPause {

        private readonly IProfileService profileService;
        private readonly ITelescopeMediator telescope;
        private readonly IGuiderMediator guider;
        private readonly IImagingMediator imaging;
        private readonly IFilterWheelMediator filterWheel;
        private readonly IDomeMediator dome;
        private readonly IDomeFollower domeFollower;

        /// <summary>Creates the handler from the mediators NINA's Centre instruction needs.</summary>
        public SentinelMountPause(
            IProfileService profileService,
            ITelescopeMediator telescope,
            IGuiderMediator guider,
            IImagingMediator imaging,
            IFilterWheelMediator filterWheel,
            IDomeMediator dome,
            IDomeFollower domeFollower) {

            this.profileService = profileService;
            this.telescope = telescope;
            this.guider = guider;
            this.imaging = imaging;
            this.filterWheel = filterWheel;
            this.dome = dome;
            this.domeFollower = domeFollower;
        }

        /// <summary>
        /// Whether the mount is connected, unparked and not tracking: the state an exposure
        /// must not start in. False when nothing can be read.
        /// </summary>
        public bool IsStoppedUnparked() {
            try {
                var info = telescope.GetInfo();
                return info is not null && info.Connected && !info.AtPark && !info.TrackingEnabled;
            } catch (Exception) {
                return false;
            }
        }

        /// <summary>Stops guiding, then tracking. Null when there was nothing to stop.</summary>
        public async Task<SentinelMountHold?> HoldAsync(CancellationToken token) {
            var info = telescope.GetInfo();
            if (info is null || !info.Connected) {
                Logger.Info("PFR Sentinel: the mount is not connected, so the pause leaves it alone.");
                return null;
            }

            if (info.AtPark) {
                Logger.Info("PFR Sentinel: the mount is parked, so the pause leaves it alone.");
                return null;
            }

            if (!info.TrackingEnabled) {
                Logger.Info("PFR Sentinel: the mount is already not tracking, so the pause leaves it alone.");
                return null;
            }

            Coordinates? position = null;
            try {
                position = telescope.GetCurrentPosition();
            } catch (Exception ex) {
                Logger.Warning($"PFR Sentinel: could not read the mount position before stopping it ({ex.GetType().Name}: {ex.Message}).");
            }

            // Guiding first: a guider correcting a mount that has stopped tracking chases the star.
            bool stoppedGuiding = false;
            try {
                stoppedGuiding = await guider.StopGuiding(token).ConfigureAwait(false);
            } catch (OperationCanceledException) {
                throw;
            } catch (Exception ex) {
                Logger.Warning($"PFR Sentinel: could not stop guiding for the pause ({ex.GetType().Name}: {ex.Message}).");
            }

            bool stoppedTracking = telescope.SetTrackingEnabled(false);
            if (!stoppedTracking) {
                Logger.Warning("PFR Sentinel: the mount refused to stop tracking; it keeps tracking through this pause.");
            } else {
                Logger.Info("PFR Sentinel: the pause is a long one - guiding and tracking stopped until conditions are OK again.");
            }

            return new SentinelMountHold {
                StoppedTracking = stoppedTracking,
                StoppedGuiding = stoppedGuiding,
                Position = position,
            };
        }

        /// <summary>Tracking on, back on the target, guiding on - in that order.</summary>
        /// <exception cref="SequenceEntityFailedException">
        /// The mount was parked or disconnected during the pause, or will not track.
        /// </exception>
        public async Task RestoreAsync(SentinelMountHold hold, ISequenceContainer? context, IProgress<ApplicationStatus>? progress, CancellationToken token) {
            var info = telescope.GetInfo();
            if (info is null || !info.Connected) {
                throw new SequenceEntityFailedException(
                    "PFR Sentinel: the mount was disconnected during the pause, so it could not be put back on the target.");
            }

            if (info.AtPark) {
                // Parked by something else (a safety chain, the operator). Not ours to undo.
                throw new SequenceEntityFailedException(
                    "PFR Sentinel: the mount was parked during the pause. It is left parked; the sequence has to unpark and slew.");
            }

            if (!info.TrackingEnabled && !telescope.SetTrackingEnabled(true)) {
                throw new SequenceEntityFailedException(
                    "PFR Sentinel: the mount would not start tracking again after the pause.");
            }

            Coordinates? target = ItemUtility.RetrieveContextCoordinates(context)?.Coordinates;
            if (target is not null) {
                Logger.Info("PFR Sentinel: slewing back to the sequence target and centring after the pause.");
                try {
                    var centre = new Center(
                        profileService, telescope, imaging, filterWheel, guider, dome, domeFollower,
                        new PlateSolverFactoryProxy(), new WindowServiceFactory()) {
                        Coordinates = new InputCoordinates(target),
                    };
                    await centre.Execute(progress, token).ConfigureAwait(false);
                } catch (OperationCanceledException) {
                    throw;
                } catch (Exception ex) {
                    // The slew comes first inside Centre, so the mount is on the target's
                    // side of the pier and tracking even when the solve fails under cloud.
                    Logger.Warning($"PFR Sentinel: centring after the pause failed ({ex.GetType().Name}: {ex.Message}). The mount was slewed to the target; imaging carries on from there.");
                }
            } else if (hold.Position is not null) {
                Logger.Info("PFR Sentinel: no target in this part of the sequence; slewing back to where the mount pointed before the pause (no plate solve).");
                await telescope.SlewToCoordinatesAsync(hold.Position, token).ConfigureAwait(false);
            } else {
                Logger.Warning("PFR Sentinel: tracking is back on, but there is no target and no saved position to slew to; the mount is where the pause left it.");
            }

            if (hold.StoppedGuiding) {
                bool guiding = false;
                try {
                    guiding = await guider.StartGuiding(false, progress, token).ConfigureAwait(false);
                } catch (OperationCanceledException) {
                    throw;
                } catch (Exception ex) {
                    Logger.Warning($"PFR Sentinel: starting the guider after the pause failed ({ex.GetType().Name}: {ex.Message}).");
                }

                if (!guiding) {
                    Logger.Warning("PFR Sentinel: guiding did not start again after the pause.");
                }
            }
        }
    }
}
