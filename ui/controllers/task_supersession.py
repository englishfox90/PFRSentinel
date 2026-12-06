"""Which queued processing tasks are already out of date.

A settings edit reprocesses the last frame so the user sees the change. The
GUI debounces those requests, but a full 12.6 MP pass takes several seconds on
a low-power PC (issue #191: ~5 s per frame on an Intel N150), so a run of
edits still queued one reprocess per pause, and the worker ran them all, each
with settings already replaced by the next. Only the newest one matters: a
reprocess is out of date once another reprocess, or a live frame (which is
processed with the newer settings anyway), has been queued after it.

Live frames are never skipped: each is a capture, with its own outputs.
"""
import threading

from services.logger import app_logger


class TaskSupersession:
    """Stamps tasks as they are queued; answers whether a reprocess is stale."""

    def __init__(self):
        self._lock = threading.Lock()
        self._latest = 0

    def stamp(self, task) -> None:
        """Called as ``task`` is queued (any thread)."""
        with self._lock:
            self._latest += 1
            task.queued_seq = self._latest

    def is_superseded(self, task) -> bool:
        """True for a reprocess with anything queued after it."""
        if not getattr(task, 'reprocess', False):
            return False
        with self._lock:
            return getattr(task, 'queued_seq', self._latest) < self._latest

    def skip(self, task, task_queue) -> bool:
        """For the worker loop: drop ``task`` (marking it done) when superseded."""
        if not self.is_superseded(task):
            return False
        task_queue.task_done()
        app_logger.debug("Reprocess skipped: newer settings already queued")
        return True
