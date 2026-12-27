"""
Text-to-speech for Jaguar AI, with a real Stop button.

Thread-safety notes:
  - All pyttsx3 engine operations are serialized behind _engine_op_lock so
    a speaking thread's say()+runAndWait() cannot race with
    stop_speaking()'s engine.stop() called from another thread.
  - pygame.mixer initialization is serialized behind _mixer_lock so two
    threads cannot call init() concurrently.
"""

import logging
import os
import tempfile
import threading

import pyttsx3

import state
from languages import get_gtts_code

logger = logging.getLogger(__name__)

_engine_lock = threading.Lock()
_engine = None

_engine_op_lock = threading.Lock()

_stop_event = threading.Event()
_mixer_ready = False
_mixer_lock = threading.Lock()


def _get_engine():
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = pyttsx3.init()
            _engine.setProperty("rate", 170)
        return _engine


def _ensure_mixer():
    global _mixer_ready
    with _mixer_lock:
        if not _mixer_ready:
            import pygame

            pygame.mixer.init()
            _mixer_ready = True


def stop_speaking():
    """Interrupt whatever is currently being spoken, immediately."""
    _stop_event.set()

    # Serialize with any in-progress speak() so engine.stop() and
    # engine.say()/runAndWait() never run concurrently.
    with _engine_op_lock:
        try:
            engine = _get_engine()
            engine.stop()
        except (RuntimeError, OSError, AttributeError):
            logger.exception("Failed to stop pyttsx3 engine")

        try:
            if _mixer_ready:
                import pygame

                pygame.mixer.music.stop()
        except (ImportError, RuntimeError, OSError, AttributeError):
            logger.exception("Failed to stop pygame audio")

    state.set_speaking(False)


def _speak_pyttsx3(text):
    with _engine_op_lock:
        engine = _get_engine()
        engine.say(text)
        engine.runAndWait()


def _speak_gtts(text, lang_code):
    import pygame
    from gtts import gTTS

    _ensure_mixer()

    tmp_path = None
    try:
        tmp_fd, tmp_path = tempfile.mkstemp(suffix=".mp3")
        os.close(tmp_fd)

        gTTS(text=text, lang=lang_code).save(tmp_path)

        pygame.mixer.music.load(tmp_path)
        pygame.mixer.music.play()

        while pygame.mixer.music.get_busy():
            if _stop_event.is_set():
                pygame.mixer.music.stop()
                break
            pygame.time.wait(100)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def speak(text, language="English"):

    if not text:
        return

    _stop_event.clear()
    gtts_code = get_gtts_code(language)

    state.set_speaking(True)
    try:
        if gtts_code:
            _speak_gtts(text, gtts_code)
        else:
            _speak_pyttsx3(text)

    except (
        RuntimeError,
        OSError,
        ValueError,
        TypeError,
        ImportError,
    ):
        logger.exception("Speaker error (%s)", language)

        if gtts_code and not _stop_event.is_set():
            try:
                _speak_pyttsx3(text)  # last-resort fallback
            except (
                RuntimeError,
                OSError,
                ValueError,
                TypeError,
                ImportError,
            ):
                logger.exception("Speaker fallback failed")
    finally:
        state.set_speaking(False)


def speak_async(text, language="English"):
    """Fire-and-forget version so callers (e.g. Flask routes) don't
    block the HTTP response while Jaguar talks."""
    threading.Thread(target=speak, args=(text, language), daemon=True).start()
