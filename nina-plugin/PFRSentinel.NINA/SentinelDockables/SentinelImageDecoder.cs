#nullable enable
using System;
using System.IO;
using System.Windows.Media.Imaging;

namespace PFRSentinel.NINA.SentinelDockables {

    /// <summary>
    /// Turns the bytes of <c>GET /latest</c> into a frozen <see cref="BitmapSource"/>.
    /// </summary>
    /// <remarks>
    /// Decoding happens on the poll thread, not the UI thread, so the result must be
    /// frozen before it crosses over — an unfrozen <see cref="BitmapSource"/> belongs to
    /// the thread that made it and throws on first use anywhere else.
    /// <para>
    /// <see cref="BitmapCacheOption.OnLoad"/> is what makes that possible: it decodes
    /// eagerly, so the frame does not keep a reference to the stream and the bitmap can
    /// be frozen straight away.
    /// </para>
    /// <para>
    /// Frames wider than <see cref="MaxDecodeWidth"/> are decoded straight to that
    /// width. The dockable never shows more, and a full-size decode held tens of MB
    /// per frame in NINA's process (issue #191: NINA grew by ~400 MB).
    /// </para>
    /// </remarks>
    internal static class SentinelImageDecoder {

        /// <summary>Widest frame kept in memory; a dockable panel is narrower.</summary>
        internal const int MaxDecodeWidth = 1280;

        /// <summary>Decodes image bytes, returning null and a reason on failure.</summary>
        /// <param name="data">Bytes from <c>/latest</c>.</param>
        /// <param name="error">Set to an operator-facing reason when decoding fails.</param>
        public static BitmapSource? TryDecode(byte[] data, out string? error) {
            error = null;

            if (data.Length == 0) {
                error = "Sentinel returned an empty image.";
                return null;
            }

            try {
                using var stream = new MemoryStream(data, writable: false);
                int width = SourceWidth(stream);
                stream.Position = 0;

                var bitmap = new BitmapImage();
                bitmap.BeginInit();
                bitmap.CacheOption = BitmapCacheOption.OnLoad;
                bitmap.CreateOptions = BitmapCreateOptions.PreservePixelFormat;
                // Setting only the width keeps the aspect ratio. Never set it on a
                // narrower frame: WPF would scale that one up.
                if (width > MaxDecodeWidth) {
                    bitmap.DecodePixelWidth = MaxDecodeWidth;
                }
                bitmap.StreamSource = stream;
                bitmap.EndInit();

                if (bitmap.CanFreeze) {
                    bitmap.Freeze();
                    return bitmap;
                }

                // Not expected with OnLoad, but a bitmap that cannot be frozen would
                // fault the UI thread rather than this one, which is much harder to
                // trace. Copy it into something that can be.
                var copy = new WriteableBitmap(bitmap);
                copy.Freeze();
                return copy;
            } catch (Exception ex) {
                error = $"The latest frame could not be decoded ({ex.GetType().Name}).";
                return null;
            }
        }

        /// <summary>Pixel width from the image header, without decoding the pixels.</summary>
        private static int SourceWidth(Stream stream) {
            var decoder = BitmapDecoder.Create(
                stream, BitmapCreateOptions.DelayCreation, BitmapCacheOption.None);
            return decoder.Frames.Count > 0 ? decoder.Frames[0].PixelWidth : 0;
        }
    }
}
