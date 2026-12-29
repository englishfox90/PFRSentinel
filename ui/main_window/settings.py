from PySide6.QtCore import QTimer

from services.logger import app_logger
from services.host_platform import IS_WINDOWS


class _MainWindowSettingsMixin:

    # =========================================================================
    # CAPTURE CONTROL API TOKEN
    # =========================================================================

    def ensure_control_token(self) -> str:
        """Mint the capture-control token if the API is enabled, and return it.

        Owned by the window rather than the panel: panels stay layout-only, and
        pushing the token to a live server is app state, not presentation.
        Returns "" when the control API is disabled — which is what keeps the
        control routes failing closed.
        """
        from services import api_auth
        token = api_auth.resolve_control_token(self.config)
        self._apply_control_token(token)
        return token

    def regenerate_control_token(self) -> str:
        """Replace the control token, invalidating the previous one."""
        from services import api_auth
        output = dict(self.config.get('output', {}) or {})
        output['api_token'] = api_auth.generate_token()
        self.config.set('output', output)
        self.config.save()
        return self.ensure_control_token()

    def _apply_control_token(self, token):
        """Push a token change to an already-running server.

        _ensure_output_servers_started() only reconciles the *enabled* flag, so
        without this a toggle or a regenerate would not take effect until the
        next restart — the classic "I changed it and nothing happened" bug.
        """
        if getattr(self, 'web_server', None) is not None:
            try:
                self.web_server.set_control_token(token)
            except Exception as e:
                app_logger.error(f"Could not apply control token to web server: {e}")

    # =========================================================================
    # NINA PLUGIN
    # =========================================================================

    def nina_plugin_controller(self):
        """Lazily built so a headless/testing window pays nothing for it."""
        controller = getattr(self, '_nina_plugin_controller', None)
        if controller is None:
            from ui.controllers.nina_plugin_controller import NinaPluginController
            controller = NinaPluginController(self)
            controller.status_ready.connect(self._on_nina_plugin_status)
            controller.action_finished.connect(self._on_nina_plugin_action_finished)
            controller.busy_changed.connect(self._on_nina_plugin_busy)
            self._nina_plugin_controller = controller
        return controller

    def run_nina_plugin_action(self, action: str) -> bool:
        """Run install / remove / refresh off the GUI thread.

        Owned by the window for the same reason as the control token: the panel
        is layout-only, and the file I/O has to leave the GUI thread.
        """
        try:
            return self.nina_plugin_controller().run(action)
        except Exception as e:
            app_logger.error(f"NINA plugin action '{action}' failed to start: {e}")
            return False

    def refresh_nina_plugin_status(self) -> bool:
        # NINA (and the plugin DLL it loads) is Windows-only — skip so no
        # controller thread spins up on macOS/Linux.
        if not IS_WINDOWS:
            return False
        return self.run_nina_plugin_action('refresh')

    def _on_nina_plugin_status(self, status):
        self._maybe_nudge_nina_plugin_stale(status)
        panel = getattr(self, 'nina_panel', None)
        if panel is not None and hasattr(panel, 'set_nina_plugin_status'):
            panel.set_nina_plugin_status(status)

    def _on_nina_plugin_action_finished(self, result):
        # Verbatim: the service already distinguishes "close NINA first" from a
        # real failure, and rewording it here would lose that.
        self._notify(result.message, 'info' if result.ok else 'warning')

    def _on_nina_plugin_busy(self, busy):
        panel = getattr(self, 'nina_panel', None)
        if panel is not None and hasattr(panel, 'set_nina_plugin_busy'):
            panel.set_nina_plugin_busy(busy)

    def _maybe_nudge_nina_plugin_stale(self, status):
        """One nudge per session when NINA reads from a folder we're not in.

        Only for 'stale' — an absent or current plugin is not a problem, and a
        notification on every start for those would train the user to ignore it.
        """
        if getattr(self, '_nina_plugin_nudged', False):
            return
        from services.nina_plugin_install import STATUS_STALE
        if getattr(status, 'status', '') != STATUS_STALE:
            return
        self._nina_plugin_nudged = True
        self._notify(f"NINA plugin: {status.message}", 'warning')

    # =========================================================================
    # SETTINGS
    # =========================================================================

    def _reconcile_alpaca_safety(self):
        from services.alpaca_safety import alpaca_safety_service
        try:
            alpaca_safety_service.reconcile(self.config.get('ml_models', {}))
        except Exception as e:
            app_logger.warning(f"Alpaca SafetyMonitor reconcile failed: {e}")

    def _on_settings_changed(self):
        if self.is_loading_config:
            return
        self._schedule_config_save()

        self._init_weather_service(from_settings_save=True)

        self._update_service_status()

        # W8: apply a runtime webserver_enabled toggle live (reconciler is idempotent).
        # Reconcile while capturing, OR whenever a server is already up so an idle
        # disable actually stops it (the server outlives stop_capture by design).
        if self.is_capturing or self.web_server is not None:
            self._ensure_output_servers_started()

        self._reconcile_alpaca_safety()

        self._update_start_button()

        # Timelapse-panel edits change what the "Same as Timelapse" schedule
        # preview would show, even though the schedule card itself didn't fire.
        camera_widget = getattr(getattr(self, 'capture_panel', None), 'camera_widget', None)
        if hasattr(camera_widget, 'schedule_source_rows'):
            camera_widget.schedule_source_rows.refresh_preview(self.config)

        # Live update camera settings if capturing (e.g., target brightness, auto-exposure)
        # Debounced to avoid spamming SDK calls during slider drags
        if self.is_capturing and self.camera_controller:
            if not hasattr(self, '_settings_update_timer'):
                self._settings_update_timer = QTimer(self)
                self._settings_update_timer.setSingleShot(True)
                self._settings_update_timer.timeout.connect(
                    self.camera_controller.update_settings
                )
            self._settings_update_timer.start(300)

        self.config_changed.emit()

    def _on_allsky_panel_changed(self, cfg: dict) -> None:
        if cfg.get('_action') == 'calibrate':
            self.allsky_controller.start_calibration()
            return
        if cfg.get('_action') == 'guided_calibrate':
            self._open_guided_calibration()
            return
        if cfg.get('_action') == 'calibration_history':
            self._open_calibration_history()
            return
        if cfg.get('_action') == 'reset_calibration':
            self.allsky_controller.reset_calibration()
            return
        if cfg.get('_action') == 'dump_buffer':
            self.allsky_controller.dump_calibration_buffer()
            return
        if cfg.get('_action') == 'reset_equipment_map':
            self.allsky_controller.reset_equipment_map()
            return
        # Preserve calibration_file from existing config
        existing = self.config.get('allsky_overlay', {})
        cfg['calibration_file'] = existing.get('calibration_file', '')
        self.config.set('allsky_overlay', cfg)
        self.save_config()

    def _open_guided_calibration(self) -> None:
        """Prepare data and open the guided-calibration dialog."""
        prep = self.allsky_controller.prepare_guided_calibration()
        if not prep:
            return  # controller already emitted a status explaining why
        session = dlg = None
        try:
            from ui.panels.allsky_guided_dialog import GuidedCalibrationDialog
            session = self.allsky_controller.begin_guided_session(prep)
            dlg = GuidedCalibrationDialog(prep, parent=self)
            dlg.solve_requested.connect(session.solve)
            dlg.hints_requested.connect(session.request_hints)
            dlg.discard_requested.connect(session.discard)
            dlg.display_stretch_changed.connect(
                self.allsky_controller.remember_display_stretch)
            session.solving.connect(dlg.show_solving)
            session.solved.connect(dlg.show_solved)
            session.failed.connect(dlg.show_failed)
            session.hints_ready.connect(dlg.show_hints)
            # Bound methods only. A closure over dlg connected to dlg's own
            # signal is a cycle Python's GC cannot see through Qt, and it
            # kept the dialog, its full-resolution pixmap and both prep
            # frames alive for the life of the process.
            dlg.save_requested.connect(session.save)
            session.saved.connect(dlg.show_saved)

            if dlg.exec() and dlg.saved:
                self._notify("Guided calibration saved — the all-sky overlay "
                             "now uses it.", 'info')
        except Exception as e:
            app_logger.error(f"Guided calibration dialog failed: {e}")
        finally:
            if session is not None:
                session.close()
            if dlg is not None:
                dlg.deleteLater()

    def _open_calibration_history(self) -> None:
        """Open the calibration history; a restore goes through its controller."""
        dlg = None
        try:
            from ui.controllers.calibration_history_controller import (
                CalibrationHistoryController)
            from ui.panels.allsky_calibration_history_dialog import (
                CalibrationHistoryDialog)
            history = CalibrationHistoryController(self.allsky_controller)
            dlg = CalibrationHistoryDialog(history.entries(), parent=self)
            # Bound methods only: a closure over dlg on its own signal is a
            # cycle the GC cannot see through Qt (see the guided dialog).
            dlg.restore_requested.connect(history.restore)
            history.restore_finished.connect(dlg.show_result)
            if dlg.exec() and dlg.restored:
                self._notify("Calibration restored — the all-sky overlay now "
                             "uses it.", 'info')
        except Exception as e:
            app_logger.error(f"Calibration history dialog failed: {e}")
        finally:
            if dlg is not None:
                dlg.deleteLater()

    def _on_allsky_settings_changed(self) -> None:
        try:
            self.allsky_panel.load_from_config(self.config.get('allsky_overlay', {}))
        except Exception as e:
            app_logger.error(f"_on_allsky_settings_changed crashed: {e}")

    # A slider drag reports every step; the edits apply at once in memory
    # and one write follows the last of them.
    CONFIG_SAVE_DELAY_MS = 750

    def _schedule_config_save(self):
        timer = getattr(self, '_config_save_timer', None)
        if timer is None:
            timer = self._config_save_timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self.save_config)
        timer.start(self.CONFIG_SAVE_DELAY_MS)

    def save_config(self):
        if self.is_loading_config:
            return
        timer = getattr(self, '_config_save_timer', None)
        if timer is not None:
            timer.stop()
        try:
            self.config.save()
            app_logger.debug("Configuration saved")
        except Exception as e:
            app_logger.error(f"Failed to save config: {e}")

    def load_config(self):
        self.is_loading_config = True
        try:
            self.capture_panel.load_from_config(self.config)
            self.output_panel.load_from_config(self.config)
            self.nina_panel.load_from_config(self.config)
            self.processing_panel.load_from_config(self.config)
            self.overlay_panel.load_from_config(self.config)
            self.timelapse_panel.load_from_config(self.config)
            self.allsky_panel.load_from_config(self.config.get('allsky_overlay', {}))
            self.meteor_panel.load_from_config(self.config.get('meteor', {}))
            self.allsky_controller.load_from_config()
            self.settings_panel.load_from_config(self.config)
            self.logs_panel.load_from_config(self.config)

            output_dir = self.config.get('output_directory', '')
            self.live_panel.set_output_directory(output_dir)

            self._update_service_status()

            self._init_weather_service()

            app_logger.debug("Configuration loaded")
        except Exception as e:
            app_logger.error(f"Failed to load config: {e}")
        finally:
            self.is_loading_config = False
            self._update_start_button()
            # Startup state for the NINA card, and the stale-install nudge.
            # Outside the try above so a config-load failure doesn't skip it.
            self.refresh_nina_plugin_status()

    def _init_weather_service(self, from_settings_save=False):
        try:
            from services.weather import WeatherService

            weather_config = self.config.get('weather', {})
            api_key = weather_config.get('api_key', '')
            location = weather_config.get('location', '')
            latitude = weather_config.get('latitude', '')
            longitude = weather_config.get('longitude', '')
            units = weather_config.get('units', 'metric')

            has_coords = bool(latitude and longitude)
            has_location = bool(location)

            # Every edit on any settings page lands here. Rebuilding an
            # unchanged service threw away its 10-minute cache (an API call
            # on the next frame) and sent a PostHog event per slider tick.
            fingerprint = (api_key, location, latitude, longitude, units)
            if from_settings_save and fingerprint == getattr(self, '_weather_fingerprint', None):
                return
            self._weather_fingerprint = fingerprint

            if api_key and (has_coords or has_location):
                self.weather_service = WeatherService(
                    api_key, location, units,
                    latitude=latitude if latitude else None,
                    longitude=longitude if longitude else None
                )
                # Log the mode, never the values: the log ships in support
                # bundles whose config copy redacts exactly these keys.
                loc_info = "coordinates" if has_coords else "named location"
                app_logger.info(f"Weather service initialized from {loc_info}, {units} units")
                if from_settings_save:
                    from services.posthog_service import capture_event
                    capture_event('weather_configured', {'units': units})
            else:
                self.weather_service = None
                app_logger.debug("Weather service not configured (missing API key or location/coordinates)")
        except Exception as e:
            app_logger.error(f"Failed to initialize weather service: {e}")
            self.weather_service = None
        # A running watcher copied the previous instance at start; hand it the
        # rebuilt one so an edit reaches the next frame, not the next restart.
        watcher = getattr(getattr(self, 'watch_controller', None), 'watcher', None)
        if watcher is not None:
            watcher.set_weather_service(self.weather_service)

    def _update_service_status(self):
        output_config = self.config.get('output', {})
        web_enabled = output_config.get('webserver_enabled', False)
        web_running = self.web_server is not None and self.web_server.running
        self.app_bar.set_web_status(web_enabled, web_running)

        discord_config = self.config.get('discord', {})
        discord_enabled = discord_config.get('enabled', False)
        self.app_bar.set_discord_status(discord_enabled)
