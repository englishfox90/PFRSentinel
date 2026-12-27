"""
Headless runner for PFR Sentinel
Runs camera capture without GUI for server/scheduled task deployments

Usage:
    python main.py --auto-start --headless                   # Run until Ctrl+C
    python main.py --auto-start --headless --auto-stop 3600  # Run for 1 hour
"""
import os
import signal
import threading
import time
from datetime import datetime

from . import api_auth
from .logger import app_logger
from .config import Config
from .camera import ZWOCamera
from .camera.camera_utils import get_selected_camera_name
from .camera.camera_source import active_camera_profile, alpaca_settings, camera_source, is_alpaca
from .heap_release import release_free_heap
from .headless_alpaca import after_failed_frame, log_failure_trace, note_good_frame, open_alpaca_camera
from .capture_schedule_window import gate_for_config
from .output_crop import METADATA_KEY as CROP_METADATA_KEY, apply_output_crop
from .web_image_encode import encode_for_web
from .web_output import WebOutputServer
from .zwo_sdk_library import missing_library_help, resolve_library_path
from .processor import add_overlays
from .cleanup import run_cleanup
from .library import ImageLibrary


class HeadlessRunner:
    """Runs camera capture without a GUI
    
    Loads config, initializes camera, captures images, and serves via webserver.
    Designed for background/server operation.
    """
    
    def __init__(self, auto_stop: int = None):
        """
        Args:
            auto_stop: Stop after this many seconds (None = run forever)
        """
        self.auto_stop = auto_stop
        self.running = False
        self.config = Config()
        self.zwo_camera = None
        self.web_server = None
        self.image_library = None
        self.image_count = 0
        self._last_capture_epoch = None  # Unix ts of last successful frame (for /status)
        self._last_error = None          # Most recent capture error (for /status health)
        self._last_error_epoch = None    # When it happened — lets the control API tell a
                                         # new failure from the same fault reported again
        self._last_webserver_retry = 0.0  # Throttles web-server bind re-attempts
        self._shutdown_event = threading.Event()
        # Set = capture paused by the control API. Distinct from _shutdown_event:
        # pausing must not tear down the process, or a sequencer's "Stop at dawn"
        # would leave nothing running to receive "Start at dusk".
        self._paused = threading.Event()
        # Set whenever shutdown or a pause/resume happens, so the loop's waits
        # end immediately instead of up to a full capture interval later.
        self._wake = threading.Event()
        self._auto_stop_timer = None
        
        # Register signal handlers for graceful shutdown
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)
    
    def _signal_handler(self, signum, frame):
        """Handle shutdown signals (Ctrl+C, kill)"""
        app_logger.info(f"Received signal {signum}, initiating graceful shutdown...")
        self.stop()
    
    def _log(self, message: str):
        """Log message to app logger"""
        app_logger.info(message)
        print(f"[{datetime.now().strftime('%H:%M:%S')}] {message}")
    
    def start(self):
        """Start headless capture"""
        self._log("=" * 60)
        self._log("PFR Sentinel - Headless Mode")
        self._log("=" * 60)
        
        try:
            # Load configuration
            self._log("Loading configuration...")
            self._load_config()

            # Rolling image library — archives downscaled frames off the hot
            # path and backs the /library endpoints. Start before the web server
            # so it can be handed in. enqueue() no-ops while library.enabled is
            # false, so this is safe to start unconditionally.
            self.image_library = ImageLibrary(lambda: self.config.data)
            self.image_library.start()

            # Start web server if configured
            if self._webserver_mode_enabled():
                self._start_webserver()
            
            # Initialize camera
            self._log("Initializing camera...")
            if not self._init_camera():
                self._log("ERROR: Failed to initialize camera")
                return False
            
            # Start capture loop
            self.running = True
            self._log(f"Starting capture loop (interval: {self.config.get('zwo_interval', 5.0)}s)")
            
            if self.auto_stop and self.auto_stop > 0:
                self._log(f"Auto-stop scheduled in {self.auto_stop} seconds")
                # Schedule auto-stop. Keep the reference and daemonize it: an
                # un-cancelled, non-daemon Timer otherwise blocks interpreter
                # exit on an early Ctrl+C for up to the remaining duration.
                self._auto_stop_timer = threading.Timer(self.auto_stop, self.stop)
                self._auto_stop_timer.daemon = True
                self._auto_stop_timer.start()
            else:
                self._log("Running until Ctrl+C or kill signal...")
            
            self._capture_loop()
            
            return True
            
        except Exception as e:
            self._log(f"ERROR: {e}")
            import traceback
            self._log(traceback.format_exc())
            return False
        finally:
            self._cleanup()
    
    def stop(self):
        """Stop headless capture. Idempotent — safe to call from both the
        signal handler and the auto-stop Timer (or either one twice)."""
        self._log("Stopping capture...")
        self.running = False
        self._shutdown_event.set()
        self._wake.set()
        if self._auto_stop_timer is not None:
            self._auto_stop_timer.cancel()
    
    def _load_config(self):
        """Load and validate configuration"""
        self.config.load()

        profile = self._active_profile()

        # Log key settings
        if is_alpaca(self.config):
            alpaca = alpaca_settings(self.config)
            cam_name = alpaca['name']
            self._log(f"  Alpaca server: {alpaca['host'] or '(not set)'}:{alpaca['port']} "
                      f"#{alpaca['device_number']}")
        else:
            cam_name = get_selected_camera_name(self.config)
            self._log(f"  SDK Path: {self.config.get('zwo_sdk_path')}")
        self._log(f"  Camera: {cam_name or 'Default'}")
        self._log(f"  Exposure: {profile.get('exposure_ms', 100)}ms")
        self._log(f"  Gain: {profile.get('gain', 100)}")
        self._log(f"  Interval: {self.config.get('zwo_interval', 5.0)}s")
        self._log(f"  Output Mode: {self.config.get('output', {}).get('mode', 'file')}")
        self._log(f"  Output Dir: {self.config.get('output_directory')}")

    def _active_profile(self) -> dict:
        """Return the active camera's profile, or DEFAULT_CAMERA_PROFILE if no camera selected."""
        from services.config import DEFAULT_CAMERA_PROFILE
        if is_alpaca(self.config):
            return active_camera_profile(self.config)
        cam_name = get_selected_camera_name(self.config)
        if not cam_name:
            return dict(DEFAULT_CAMERA_PROFILE)
        serial = self.config.get('zwo_selected_camera_serial', '')
        return self.config.get_camera_profile(cam_name, serial) or dict(DEFAULT_CAMERA_PROFILE)
    
    # Minimum seconds between web-server bind re-attempts.
    _WEBSERVER_RETRY_SEC = 15.0

    def _webserver_mode_enabled(self) -> bool:
        # The modern GUI writes output.webserver_enabled; only legacy configs
        # carry output.mode == 'webserver'. Honour both so headless web
        # monitoring isn't silently dead for current configs (W1).
        output = self.config.get('output', {})
        return bool(output.get('webserver_enabled', False)) or output.get('mode') == 'webserver'

    def _ensure_webserver(self):
        """Re-attempt a failed web-server bind from the capture loop.

        At logon autostart the configured bind address (a Tailscale/LAN IP)
        may not be up on any interface yet, so the initial start in start()
        fails. Without this, web output stays off for the whole session even
        though capture and file output keep working. Throttled so a persistent
        failure doesn't re-attempt (and re-log) on every frame.
        """
        if not self._webserver_mode_enabled():
            return
        if self.web_server and self.web_server.running:
            return
        if (time.time() - self._last_webserver_retry) < self._WEBSERVER_RETRY_SEC:
            return
        self._log("Retrying web server start...")
        self._start_webserver()

    def _start_webserver(self):
        """Start web server for image output"""
        # Stamp every attempt so the loop's retry throttle counts from here,
        # whether this is the initial start or a re-attempt.
        self._last_webserver_retry = time.time()
        output_config = self.config.get('output', {})

        host = output_config.get('webserver_host', '127.0.0.1')
        port = output_config.get('webserver_port', 8080)
        image_path = output_config.get('webserver_path', '/latest')
        status_path = output_config.get('webserver_status_path', '/status')
        docs_path = output_config.get('webserver_docs_path', '/docs')
        library_path = output_config.get('webserver_library_path', '/library')

        self._log(f"Starting web server on {host}:{port}...")

        control_path = output_config.get('webserver_control_path', '/capture')

        self.web_server = WebOutputServer(
            host, port, image_path, status_path, docs_path,
            library_path=library_path, image_library=self.image_library,
            control_path=control_path,
            control_token=api_auth.resolve_control_token(self.config),
            control_allowed_hosts=api_auth.allowed_control_hosts(self.config),
        )
        # No Qt loop here, so the handler runs directly on the HTTP thread —
        # it only sets/clears an Event, which the capture loop observes.
        self.web_server.register_capture_command_handler(self._handle_capture_command)
        if self.web_server.start():
            self._log(f"✓ Web server running: {self.web_server.get_url()}")
            self._log(f"  Status endpoint: {self.web_server.get_status_url()}")
        else:
            self._log("⚠ Failed to start web server")
            self.web_server = None
    
    def _init_camera(self) -> bool:
        """Open the configured camera: ZWO over USB, or an Alpaca server."""
        if is_alpaca(self.config):
            try:
                self.zwo_camera = open_alpaca_camera(self.config, self._log)
            except Exception as e:
                self._log(f"ERROR initializing Alpaca camera: {e}")
                self.zwo_camera = None
            return self.zwo_camera is not None
        try:
            sdk_path = resolve_library_path(self.config.get('zwo_sdk_path'))
            if not sdk_path:
                for line in missing_library_help():
                    self._log(line)
                return False
            
            # Get camera settings from the active camera's profile.
            from services.config import DEFAULT_CAMERA_PROFILE
            profile = self._active_profile()
            exposure_ms = profile.get('exposure_ms', DEFAULT_CAMERA_PROFILE['exposure_ms'])
            exposure_sec = exposure_ms / 1000.0

            self.zwo_camera = ZWOCamera(
                sdk_path=sdk_path,
                camera_index=self.config.get('zwo_selected_camera', 0),
                camera_name=get_selected_camera_name(self.config),
                camera_serial=self.config.get('zwo_selected_camera_serial', ''),
                exposure_sec=exposure_sec,
                gain=profile.get('gain', DEFAULT_CAMERA_PROFILE['gain']),
                white_balance_r=profile.get('wb_r', DEFAULT_CAMERA_PROFILE['wb_r']),
                white_balance_b=profile.get('wb_b', DEFAULT_CAMERA_PROFILE['wb_b']),
                offset=profile.get('offset', DEFAULT_CAMERA_PROFILE['offset']),
                flip=profile.get('flip', DEFAULT_CAMERA_PROFILE['flip']),
                auto_exposure=self.config.get('zwo_auto_exposure', False),
                max_exposure_sec=profile.get('max_exposure_ms', DEFAULT_CAMERA_PROFILE['max_exposure_ms']) / 1000.0,
                bayer_pattern=profile.get('bayer_pattern', DEFAULT_CAMERA_PROFILE['bayer_pattern']),
                wb_mode=self.config.get('white_balance', {}).get('mode', 'asi_auto'),
                wb_config=self.config.get('white_balance', {}),
                scheduled_capture_mode=self.config.get('scheduled_capture_mode', 'always'),
                scheduled_start_time=self.config.get('scheduled_start_time', '17:00'),
                scheduled_end_time=self.config.get('scheduled_end_time', '09:00'),
                scheduled_window_interval=self.config.get('scheduled_window_interval', 5.0)
            )
            
            self.zwo_camera.schedule_gate = gate_for_config(self.config)
            self.zwo_camera.auto_recovery_enabled = (
                self.config.get('camera_auto_recovery', True) is not False)

            # Set capture interval
            self.zwo_camera.capture_interval = self.config.get('zwo_interval', 5.0)
            
            # Set logging callback
            self.zwo_camera.on_log_callback = lambda msg: app_logger.info(msg)
            
            # Initialize SDK and connect
            if not self.zwo_camera.initialize_sdk():
                self._log("ERROR: Failed to initialize ZWO SDK")
                return False
            
            cameras = self.zwo_camera.detect_cameras()
            if not cameras:
                self._log("ERROR: No cameras detected")
                return False
            
            self._log(f"Found {len(cameras)} camera(s): {cameras}")
            
            # Connect to configured camera
            camera_index = self.config.get('zwo_selected_camera', 0)
            if camera_index >= len(cameras):
                camera_index = 0
            
            if not self.zwo_camera.connect_camera(camera_index):
                reason = getattr(self.zwo_camera, 'last_connect_error', '') or 'see the lines above'
                self._log(f"ERROR: Failed to connect to camera {camera_index}: {reason}")
                return False

            # Persist the serial learned on connect so it survives a restart and
            # can reject the wrong camera if the index later shifts.
            from services.camera.camera_identity import persist_camera_serial
            serial = getattr(self.zwo_camera, 'camera_serial', None)
            if persist_camera_serial(self.config, serial):
                self._log(f"Persisted camera serial: {serial}")

            self._log(f"✓ Connected to camera: {cameras[camera_index]}")
            return True
            
        except Exception as e:
            self._log(f"ERROR initializing camera: {e}")
            import traceback
            self._log(traceback.format_exc())
            return False
    
    def _wait(self, timeout: float):
        """Sleep up to `timeout`, waking early on shutdown or a control command.

        Without this a stop issued mid-interval is only observed when the sleep
        ends, so a `wait: true` control call times out on any rig with an
        interval longer than the client timeout.
        """
        self._wake.clear()
        deadline = time.monotonic() + timeout
        while not self._shutdown_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            if self._wake.wait(remaining):
                return

    def _capture_loop(self):
        """Main capture loop"""
        while self.running and not self._shutdown_event.is_set():
            try:
                # Self-heal a web server that failed its initial bind (e.g. the
                # Tailscale/LAN IP wasn't up yet at logon autostart).
                self._ensure_webserver()

                if self._paused.is_set():
                    self._push_capture_status(running=False, state="stopped", enabled=False)
                    self._wait(30)
                    continue

                # Publish "started" BEFORE the exposure, not after it. The loop
                # otherwise pushes nothing until a full capture+process cycle
                # completes, so a resume on a 20s all-sky exposure would not be
                # observable inside the control API's default 30s wait and the
                # NINA step would fail on a start that actually worked.
                self._push_capture_status(running=True, state="waiting")

                # Check scheduled capture window
                if not self.zwo_camera.is_within_scheduled_window():
                    self._log("Outside scheduled capture window, waiting...")
                    self._push_capture_status(running=True, state="outside_window")
                    self._wait(60)  # Check every minute
                    continue

                # Capture frame
                start_time = time.time()
                img, metadata = self.zwo_camera.capture_single_frame()
                capture_time = time.time() - start_time
                # Headless never reprocesses, so the rebuild keys (25 MB of
                # SDK bytes) would only ride along into the library queue.
                from services.camera.frame_builder import strip_cache_keys
                metadata = strip_cache_keys(metadata)

                # Process and save
                self._process_and_save(img, metadata)
                process_time = time.time() - start_time - capture_time

                self.image_count += 1
                note_good_frame(self.zwo_camera)
                self._last_capture_epoch = time.time()
                self._last_error = None
                self._last_error_epoch = None
                self._log(f"Frame {self.image_count}: {metadata.get('FILENAME', 'unknown')} "
                         f"(capture: {capture_time:.2f}s, process: {process_time:.2f}s)")
                self._push_capture_status(running=True, state="capturing")
                img = metadata = None
                release_free_heap()

                # Run cleanup if enabled
                self._run_cleanup()

                # Wait for next interval (honours variable-rate schedules)
                elapsed = time.time() - start_time
                wait_time = max(0, self.zwo_camera.effective_capture_interval - elapsed)
                if wait_time > 0:
                    self._wait(wait_time)

            except Exception as e:
                self._log(f"ERROR in capture loop: {e}")
                log_failure_trace(self.zwo_camera, e, self._log)
                self._last_error = str(e)
                self._last_error_epoch = time.time()
                self._push_capture_status(running=False, state="error")
                # Wait before retrying
                self._wait(5)
                if self.running and not self._shutdown_event.is_set():
                    if after_failed_frame(self.zwo_camera, self._log):
                        self._paused.set()

    def _handle_capture_command(self, command: str):
        """Execute a control-API capture command (headless host).

        Invoked on an HTTP request thread. Only touches a threading.Event, so
        there is nothing to marshal — the capture loop picks the change up on
        its next iteration and pushes the resulting snapshot, which is what the
        waiting HTTP client polls.

        'stop' pauses rather than shutting the runner down; process lifetime is
        owned by the signal handler and --auto-stop, not by the API.
        """
        if command == "start":
            self._paused.clear()
            self._log("Capture resumed via control API")
        elif command == "stop":
            self._paused.set()
            self._log("Capture paused via control API")
            # Unlike the GUI's queued worker, capture+process here runs
            # synchronously inside _capture_loop, so by the time _paused is
            # observed there is no in-flight frame still being processed —
            # a direct trim (no delay) is safe.
            from .working_set import trim_working_set
            trim_working_set()
        else:
            raise ValueError(f"Unknown capture command: {command!r}")
        # Only the capture loop publishes status. Pushing 'stopped' from here
        # would report the target state while the loop was still mid-exposure,
        # letting a sequence park the mount under a running camera; the loop
        # then pushed 'capturing' again a moment later.
        self._wake.set()

    def _push_capture_status(self, *, running: bool, state: str, enabled: bool = True):
        """Push the current capture snapshot to the web server (headless)."""
        if not self.web_server or not self.web_server.running:
            return
        try:
            from services import api_status

            schedule = api_status.build_schedule(
                self.config, getattr(self, 'zwo_camera', None))
            interval = self.config.get('zwo_interval', 5.0)
            try:
                effective_interval = self.zwo_camera.effective_capture_interval
            except Exception:
                effective_interval = interval

            snapshot = api_status.build_capture_snapshot(
                mode="camera", camera_source=camera_source(self.config),
                enabled=enabled, running=running, state=state,
                interval_seconds=interval, effective_interval_seconds=effective_interval,
                schedule=schedule,
                last_capture_epoch=getattr(self, '_last_capture_epoch', None),
                last_error=getattr(self, '_last_error', None),
                last_error_epoch=getattr(self, '_last_error_epoch', None),
            )
            self.web_server.update_capture_status(snapshot)
        except Exception as e:
            self._log(f"Error pushing capture status: {e}")
    
    def _process_and_save(self, img, metadata):
        """Process image with overlays and save/publish"""
        from PIL import Image
        
        try:
            # Apply resize if configured
            resize_percent = self.config.get('resize_percent', 100)
            if resize_percent < 100:
                new_size = (
                    int(img.width * resize_percent / 100),
                    int(img.height * resize_percent / 100)
                )
                img = img.resize(new_size, Image.LANCZOS)

            # Output framing (issue #12) — cut the output down after capture and
            # resize, before overlays anchor on the cropped edges.
            img, crop_box = apply_output_crop(img, self.config.get('output_crop', {}))
            if crop_box is not None:
                metadata[CROP_METADATA_KEY] = crop_box.as_metadata()
            else:
                metadata.pop(CROP_METADATA_KEY, None)

            # Add overlays
            overlays = self.config.get('overlays', [])
            if overlays:
                img = add_overlays(img, overlays, metadata)
            
            # Generate filename
            output_dir = self.config.get('output_directory')
            os.makedirs(output_dir, exist_ok=True)
            
            filename_pattern = self.config.get('filename_pattern', 'latestImage')
            output_format = self.config.get('output_format', 'jpg').lower()
            
            # Replace tokens in filename
            filename = filename_pattern
            filename = filename.replace('{timestamp}', datetime.now().strftime('%Y%m%d_%H%M%S'))
            filename = filename.replace('{session}', datetime.now().strftime('%Y-%m-%d'))
            
            output_path = os.path.join(output_dir, f"{filename}.{output_format}")
            
            # Save image
            if output_format in ('jpg', 'jpeg'):
                quality = self.config.get('jpg_quality', 85)
                img.save(output_path, 'JPEG', quality=quality, optimize=True)
            else:
                img.save(output_path, 'PNG', optimize=True)
            
            # Archive a downscaled copy to the rolling image library (non-blocking).
            if self.image_library:
                self.image_library.enqueue(img, metadata)

            # Push to web server if running
            if self.web_server and self.web_server.running:
                img_bytes, content_type = encode_for_web(
                    img,
                    output_format=output_format,
                    jpg_quality=self.config.get('jpg_quality', 85),
                )
                self.web_server.update_image(output_path, img_bytes, content_type=content_type)
            
        except Exception as e:
            self._log(f"ERROR processing image: {e}")
            import traceback
            self._log(traceback.format_exc())
    
    def _run_cleanup(self):
        """Run cleanup if enabled"""
        if self.config.get('cleanup_enabled', False):
            try:
                run_cleanup(self.config.data)
            except Exception as e:
                self._log(f"Cleanup error: {e}")
    
    def _cleanup(self):
        """Cleanup resources on shutdown"""
        self._log("Cleaning up resources...")
        
        try:
            if self.zwo_camera:
                self.zwo_camera.disconnect_camera()
                self._log("Camera disconnected")
        except Exception as e:
            self._log(f"Error disconnecting camera: {e}")
        
        try:
            if self.web_server:
                self.web_server.stop()
                self._log("Web server stopped")
        except Exception as e:
            self._log(f"Error stopping web server: {e}")

        try:
            if self.image_library:
                self.image_library.stop()
                self._log("Image library stopped")
        except Exception as e:
            self._log(f"Error stopping image library: {e}")
        
        self._log(f"Headless session complete. Captured {self.image_count} images.")
        self._log("=" * 60)


def run_headless(auto_stop: int = None) -> bool:
    """
    Run PFR Sentinel in headless mode
    
    Args:
        auto_stop: Stop after this many seconds (None = run forever)
    
    Returns:
        True if completed successfully, False on error
    """
    runner = HeadlessRunner(auto_stop=auto_stop)
    return runner.start()
