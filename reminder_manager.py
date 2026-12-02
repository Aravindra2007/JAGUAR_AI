"""Poll and deliver the signed-in user's Firestore reminders."""

from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from speaker import speak
import state
import db


class ReminderManager:
    def __init__(self):
        self._running = threading.Event()
        self._running.set()
        self._thread = None

    def check_reminders(self):
        while self._running.is_set():
            try:
                user_id = state.get_current_user_id()
                if user_id:
                    now = datetime.now(timezone.utc)
                    for reminder in db.list_reminders(
                        str(user_id),
                        pending_only=True,
                    ):
                        if not self._running.is_set():
                            break
                        fire_at = reminder.get("fire_at")
                        if isinstance(fire_at, str):
                            fire_at = datetime.fromisoformat(fire_at)
                        if fire_at is None:
                            fire_at = datetime.fromisoformat(
                                reminder["fire_at_iso"]
                            )
                        # Treat naive datetimes as UTC, never as local time.
                        if fire_at.tzinfo is None:
                            fire_at = fire_at.replace(tzinfo=timezone.utc)
                        fire_at = fire_at.astimezone(timezone.utc)
                        if now >= fire_at:
                            if db.mark_reminder_delivered(
                                str(user_id),
                                reminder["id"],
                            ):
                                message = reminder.get("message", "Reminder!")
                                state.set_status("Reminder Alert!")
                                speak(
                                    f"Reminder: {message}",
                                    language=state.get_language(),
                                )
            except Exception as error:
                print(f"[ReminderManager] Error: {error}")
            # Interruptible wait: stop() wakes this immediately.
            self._running.wait(30)

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._running.set()
        self._thread = threading.Thread(target=self.check_reminders, daemon=True)
        self._thread.start()
        print("[ReminderManager] Monitoring cloud reminders...")

    def stop(self):
        self._running.clear()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None


# Module-level instance; does NOT auto-start. Call start_reminder_service()
# explicitly (typically once per process) to avoid duplicate threads in
# multi-worker production deployments.
reminder_manager = ReminderManager()


def start_reminder_service():
    reminder_manager.start()


def stop_reminder_service():
    reminder_manager.stop()
