"""
App Bar Component

Slim top bar: app branding on the left, then the pipeline status sprite, the
notification bell, and a single state-driven primary action button (Stop /
Start Capture / Connect Camera).

Live telemetry (Web/Discord/Camera/capture state) lives in the StatusStrip
band directly below; this bar delegates those updates to it so existing callers
keep working.
"""
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QSizePolicy, QSpacerItem
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QPixmap
from qfluentwidgets import PushButton, PrimaryPushButton, ToolButton, Flyout, setCustomStyleSheet

from .status_sprite import StatusSpriteWidget

import os

from ..theme.tokens import Colors, Typography, Spacing, Layout
from ..theme.icons import mdi
from ..theme.styles import paint_border_lines

CONNECTED_IDLE_LABEL = "Connected · idle"
# A running session's link_state (set by the capture loop) -> pill text while
# capture is on but frames have stopped. 'ok' shows the frame count.
LINK_STATE_LABELS = {
    'reconnecting': "Reconnecting to camera…",
    'waiting': "Camera lost · retrying",
    # Alpaca: the reconnect answered but no frame has arrived since (issue #177).
    'unconfirmed': "Reconnected · waiting for a frame",
    'stalled': "Camera not finishing exposures",
    # The controller's start_state: no session exists yet (issue #211).
    'connecting': "Connecting to camera…",
    'start_retry': "Camera not connected · retrying",
}


class AppBar(QFrame):
    """Slim application bar: brand · sprite · bell · primary action."""

    start_clicked = Signal()
    stop_clicked = Signal()
    connect_clicked = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._is_capturing = False
        self._camera_connected = False
        self._idle_label = CONNECTED_IDLE_LABEL
        self._link_state = 'ok'
        self._action_mode = 'start'   # 'start' | 'stop' | 'connect'
        self._action_key = None       # skips redundant button rebuilds on the 1 Hz refresh
        self._start_enabled = True
        self._start_tooltip = ""
        self._status_generation = 0  # guards against stale delayed set_status calls
        self._status_strip = None    # set by the main window after construction
        self._setup_ui()

    def set_status_strip(self, strip):
        """Wire the telemetry strip this bar delegates Web/Discord/camera updates to."""
        self._status_strip = strip

    def _setup_ui(self):
        self.setFixedHeight(Layout.app_bar_height)
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet(f"AppBar {{ background-color: {Colors.bg_surface}; }}")

        layout = QHBoxLayout(self)
        layout.setContentsMargins(Spacing.base, 0, Spacing.base, 0)
        layout.setSpacing(Spacing.md)

        # === LEFT: App branding ===
        self.app_icon = QLabel()
        self.app_icon.setFixedSize(28, 28)
        self.app_icon.setScaledContents(False)
        try:
            from services.utils_paths import resource_path
            icon_path = resource_path('assets/app_icon.png')
            if os.path.exists(icon_path):
                pixmap = QPixmap(icon_path).scaled(
                    28, 28, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation
                )
                self.app_icon.setPixmap(pixmap)
                self.app_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        except (ImportError, FileNotFoundError, OSError):
            pass
        layout.addWidget(self.app_icon)

        self.app_name = QLabel("PFR Sentinel")
        self._style_app_name()
        layout.addWidget(self.app_name)

        # Spacer
        layout.addItem(QSpacerItem(40, 20, QSizePolicy.Expanding, QSizePolicy.Minimum))

        # Animated status sprite — visible during capture pipeline stages.
        # Fixed size: its policy is Expanding, which otherwise stretches it across
        # the whole bar so the centered animation gets lost in dead space.
        self.status_sprite = StatusSpriteWidget()
        # Wider than it is tall: the waiting speech bubble needs the room.
        self.status_sprite.setFixedSize(112, 44)
        self.status_sprite.hide()
        layout.addWidget(self.status_sprite, 0, Qt.AlignmentFlag.AlignVCenter)

        # Notification bell
        self.notification_btn = ToolButton(mdi('bell-outline'))
        self.notification_btn.setFixedSize(36, 36)
        self.notification_btn.setToolTip("Notifications")
        self.notification_btn.setCursor(Qt.PointingHandCursor)
        self.notification_btn.clicked.connect(self._show_notifications)
        layout.addWidget(self.notification_btn)

        # Badge overlay — parented to AppBar (not the button) so it can overflow
        # the button bounds without being clipped.
        from qfluentwidgets import InfoBadge
        self._notification_badge = InfoBadge.attension(0, self)
        self._notification_badge.hide()

        # Primary action: a native PrimaryPushButton reused for Start/Connect
        # (correct icon layout + standard radius), plus a red Stop button.
        # They toggle by visibility rather than re-skinning one button.
        self.primary_btn = PrimaryPushButton("Start Capture")
        self.primary_btn.setFixedHeight(34)
        self.primary_btn.setMinimumWidth(150)
        self.primary_btn.setCursor(Qt.PointingHandCursor)
        self.primary_btn.clicked.connect(self._on_primary_clicked)
        self._style_primary_btn()
        layout.addWidget(self.primary_btn)

        self.stop_btn = PushButton("Stop")
        self.stop_btn.setIcon(mdi('pause', 'white'))
        self.stop_btn.setFixedHeight(34)
        self.stop_btn.setMinimumWidth(110)
        self.stop_btn.setCursor(Qt.PointingHandCursor)
        _stop = (
            f"PushButton {{ background-color: {Colors.error_default}; color: white; "
            f"border: none; font-weight: bold; }}"
            f"PushButton:hover {{ background-color: {Colors.error_hover}; }}"
        )
        setCustomStyleSheet(self.stop_btn, _stop, _stop)
        self.stop_btn.clicked.connect(self.stop_clicked.emit)
        self.stop_btn.hide()
        layout.addWidget(self.stop_btn)

        self.update_primary_action(False, False)

    # =========================================================================
    # THEME
    # =========================================================================

    def _style_app_name(self):
        from ..theme.special_themes import display_font_active
        themed = display_font_active()
        family = f"font-family: {Typography.family_display};" if themed else ""
        self.app_name.setStyleSheet(f"""
            {family}
            font-size: {Typography.size_title if themed else Typography.size_subtitle}px;
            font-weight: {Typography.weight_regular if themed else Typography.weight_bold};
            color: {Colors.accent_text if themed else Colors.text_primary};
            border: none;
        """)

    def _style_primary_btn(self):
        # Force the label colour so it matches the icon (the iris accent is light
        # enough that qfluent would otherwise pick a darker text colour).
        # setCustomStyleSheet merges with the theme sheet, so icon padding + radius
        # are preserved and it survives accent/theme changes.
        qss = f"PrimaryPushButton {{ color: {Colors.text_on_accent}; font-weight: bold; }}"
        setCustomStyleSheet(self.primary_btn, qss, qss)

    def refresh_styles(self):
        """Re-apply inline styles from the current tokens after an accent or
        special theme change."""
        self.setStyleSheet(f"AppBar {{ background-color: {Colors.bg_surface}; }}")
        self._style_app_name()
        self._style_primary_btn()
        self._action_key = None
        self.update_primary_action(self._is_capturing, self._camera_connected)
        self.update()

    # =========================================================================
    # PRIMARY ACTION
    # =========================================================================

    def update_primary_action(self, is_capturing: bool, camera_connected: bool):
        """Toggle/relabel the primary + stop buttons for the current app state."""
        self._is_capturing = is_capturing
        self._camera_connected = camera_connected

        # The 1 Hz status timer calls this every tick; only rebuild the buttons
        # (and re-rasterize the icon) when the state actually changes.
        key = (is_capturing, camera_connected, self._start_enabled, self._start_tooltip)
        if key == self._action_key:
            return
        self._action_key = key

        if is_capturing:
            self._action_mode = 'stop'
            self.primary_btn.hide()
            self.stop_btn.show()
            return

        self.stop_btn.hide()
        self.primary_btn.show()
        if camera_connected:
            self._action_mode = 'start'
            self.primary_btn.setText("Start Capture")
            self.primary_btn.setIcon(mdi('play', Colors.text_on_accent))
            self.primary_btn.setEnabled(self._start_enabled)
            self.primary_btn.setToolTip(self._start_tooltip)
        else:
            self._action_mode = 'connect'
            self.primary_btn.setText("Connect Camera")
            self.primary_btn.setIcon(mdi('camera-plus-outline', Colors.text_on_accent))
            self.primary_btn.setEnabled(True)
            self.primary_btn.setToolTip("")

    def _on_primary_clicked(self):
        # While capturing the primary button is hidden behind Stop, but a
        # programmatic click still reaches it; it must never mean Start then.
        if self._action_mode == 'connect':
            self.connect_clicked.emit()
        elif self._action_mode == 'stop':
            self.stop_clicked.emit()
        else:
            self.start_clicked.emit()

    def set_start_enabled(self, enabled: bool, tooltip: str = ""):
        """Enable/disable the Start action (only meaningful in the 'start' state)."""
        self._start_enabled = enabled
        self._start_tooltip = tooltip
        if self._action_mode == 'start':
            self.primary_btn.setEnabled(enabled)
            self.primary_btn.setToolTip(tooltip)

    def _push_pill_state(self):
        """Drive the strip's capture/camera pill from current capture state."""
        if not self._status_strip:
            return
        if self._is_capturing and self._link_state in LINK_STATE_LABELS:
            self._status_strip.set_capture_state('reconnecting', LINK_STATE_LABELS[self._link_state])
        elif self._is_capturing:
            self._status_strip.set_capture_state('capturing')
        elif self._camera_connected:
            self._status_strip.set_capture_state('idle', self._idle_label)
        else:
            self._status_strip.set_capture_state('disconnected', "Disconnected")

    def refresh_camera_pill(self):
        """Push the pill and the primary action now instead of waiting for the
        next status tick (a click in between would hit the stale action)."""
        self.update_primary_action(self._is_capturing, self._camera_connected)
        self._push_pill_state()

    def set_capturing(self, capturing: bool):
        """Update button + pill for capturing mode."""
        self.update_primary_action(capturing, self._camera_connected)
        self._push_pill_state()
        if not capturing:
            self.status_sprite.hide()
            self.status_sprite.set_state(None)

    # =========================================================================
    # TELEMETRY DELEGATION (kept for existing callers)
    # =========================================================================

    def update_image_count(self, count: int):
        if self._status_strip:
            self._status_strip.set_frame_count(count)

    def set_camera_connected(self, connected: bool, idle_label: str = None):
        """Window-supplied readiness flag (covers camera-available + watch mode).

        ``idle_label`` replaces "Connected · idle" on the pill when the camera
        is ready to start but nothing has answered yet (an Alpaca server that
        was configured but never reached).
        """
        self._camera_connected = connected
        self._idle_label = idle_label or CONNECTED_IDLE_LABEL

    def update_status(self, is_capturing: bool, image_count: int,
                      camera_controller=None, live_panel=None):
        """Drive the action button, pill, and live-panel exposure progress."""
        self.update_image_count(image_count)

        self.update_primary_action(is_capturing, self._camera_connected)
        session = getattr(camera_controller, 'zwo_camera', None) if is_capturing else None
        self._link_state = getattr(session, 'link_state', 'ok') or 'ok'
        start_state = getattr(camera_controller, 'start_state', None) if is_capturing else None
        if isinstance(start_state, str):
            self._link_state = start_state

        if is_capturing:
            if camera_controller and hasattr(camera_controller, 'zwo_camera'):
                zwo = camera_controller.zwo_camera
                if zwo and hasattr(zwo, 'exposure_seconds') and live_panel:
                    live_panel.update_exposure_progress(
                        zwo.exposure_seconds, getattr(zwo, 'exposure_remaining', 0)
                    )
        elif live_panel:
            live_panel.hide_progress()

        self._push_pill_state()

    def set_camera_status(self, state: str, label: str = ""):
        """Immediate camera-state feedback from the capture controller.

        state in {'connected', 'idle', 'error'}; maps onto the strip's pill.
        """
        if not self._status_strip:
            return
        if self._is_capturing:
            return  # don't clobber the live capture pill
        if state == 'connected':
            self._status_strip.set_capture_state('idle', "Connected · idle")
        elif state == 'error':
            self._status_strip.set_capture_state('disconnected', label or "Camera error")
        else:
            self._status_strip.set_capture_state('disconnected', "Disconnected")

    def set_web_status(self, enabled: bool, running: bool = False):
        if self._status_strip:
            self._status_strip.set_web(enabled, running)

    def set_discord_status(self, enabled: bool):
        if self._status_strip:
            self._status_strip.set_discord(enabled)

    # =========================================================================
    # PIPELINE STATUS SPRITE
    # =========================================================================

    def set_status(self, status: str = None):
        """Update the pipeline sprite with a specific stage (or None to hide).

        Transitions away from 'stretching'/'processing' are held ~250 ms so the
        animation is always visible even when processing is fast.
        """
        self._status_generation += 1
        gen = self._status_generation

        current = self.status_sprite._state
        if current in ('stretching', 'processing') and status in ('sending', 'waiting', None):
            from PySide6.QtCore import QTimer as _QTimer
            _QTimer.singleShot(250, lambda: self._apply_status(status, gen))
        else:
            self._apply_status(status, gen)

    def _apply_status(self, status: str, generation: int):
        if generation != self._status_generation:
            return
        if status:
            self.status_sprite.set_state(status)
            self.status_sprite.show()
        else:
            self.status_sprite.set_state(None)
            self.status_sprite.hide()

    def show_sending(self, next_status, hold_ms: int = 1100):
        """Show 'sending', then move to next_status() after the hold.

        The hold is sprite-only. 'sending' is deferred 250 ms after a stretch, so
        the old 300 ms hold left it ~50 ms on screen. Any later set_status() —
        a newer frame at a fast cadence — bumps the generation and cancels this
        one, and next_status is a callable so it reads the capture state then,
        not now.
        """
        from PySide6.QtCore import QTimer as _QTimer
        self.set_status('sending')
        gen = self._status_generation
        _QTimer.singleShot(hold_ms, lambda: gen == self._status_generation and self.set_status(next_status()))

    def set_processing(self, is_processing: bool):
        """Legacy method for backward compatibility"""
        self.set_status('processing' if is_processing else None)

    # =========================================================================
    # NOTIFICATIONS
    # =========================================================================

    def _position_badge(self):
        """Place the badge at the top-right corner of the notification button."""
        btn_rect = self.notification_btn.geometry()
        badge_w = self._notification_badge.width()
        badge_h = self._notification_badge.height()
        # Center the badge on the button's top-right corner (offset outward).
        x = btn_rect.right() - badge_w // 2
        y = btn_rect.top() - badge_h // 2
        x = min(x, self.width() - badge_w)
        y = max(y, 0)
        self._notification_badge.move(x, y)
        self._notification_badge.raise_()

    def paintEvent(self, event):
        super().paintEvent(event)
        h = self.height()
        paint_border_lines(self, [(0, h - 1, self.width(), h - 1)])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._notification_badge.isVisible():
            self._position_badge()

    def showEvent(self, event):
        super().showEvent(event)
        if self._notification_badge.isVisible():
            self._position_badge()

    def update_notification_badge(self):
        """Update the notification badge count from the store."""
        from services.notification_store import get_notification_store
        count = get_notification_store().count()
        if count > 0:
            self._notification_badge.setNum(min(count, 99))
            self._notification_badge.adjustSize()
            self._notification_badge.show()
            self._position_badge()
        else:
            self._notification_badge.hide()

    def _show_notifications(self):
        """Open notification flyout anchored to the bell button."""
        from qfluentwidgets import FlyoutAnimationType
        from .notification_flyout import NotificationFlyoutView
        view = NotificationFlyoutView()
        Flyout.make(view, self.notification_btn, self.window(),
                    aniType=FlyoutAnimationType.DROP_DOWN)
