"""Confirm a roof open/closed change before anyone is told about it.

One frame's roof reading can be wrong; an alert fires only when two
consecutive frames agree on a state other than the confirmed one. The first
reading confirms silently (there was nothing to change from).
"""
from typing import Optional


class RoofChangeDebounce:
    def __init__(self, frames_to_confirm: int = 2):
        self.frames_to_confirm = frames_to_confirm
        self.confirmed_open: Optional[bool] = None
        self._pending_open: Optional[bool] = None
        self._pending_count = 0

    def update(self, roof_open: bool) -> bool:
        """Feed one frame's reading; True when it completes a confirmed change."""
        if self.confirmed_open is None:
            self.confirmed_open = roof_open
            return False
        if roof_open == self.confirmed_open:
            self._pending_open = None
            self._pending_count = 0
            return False
        if self._pending_open == roof_open:
            self._pending_count += 1
        else:
            self._pending_open = roof_open
            self._pending_count = 1
        if self._pending_count < self.frames_to_confirm:
            return False
        self.confirmed_open = roof_open
        self._pending_open = None
        self._pending_count = 0
        return True
