import re
import threading
import time

import speech_recognition as sr

import languages
import state
from router import CommandRouter
from speaker import speak, stop_speaking

CONFIRMATION_LISTEN_ATTEMPTS = 3


class VoiceListener(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)

        self.router = CommandRouter()
        self.recognizer = sr.Recognizer()

        self.running = False
        self.stop_event = threading.Event()
        self._restart_microphone = threading.Event()
        self._source_lock = threading.RLock()
        self._source = None
        self.user_id = None
        self.history_id = None

    # -------------------------
    # Start Listening
    # -------------------------

    def start_listening(self, user_id=None, history_id=None):
        with self._source_lock:
            if history_id is not None:
                self.history_id = str(history_id)
                self.user_id = str(user_id) if user_id else None
            else:
                self.user_id = str(user_id or state.get_current_user_id() or "") or None
                self.history_id = self.user_id
            self.running = True
        state.set_status("Listening...")
        speak("Jaguar is online. How can I help you?", language=state.get_language())
        print("Voice Listener Started")

    # -------------------------
    # Stop Listening
    # -------------------------

    def stop_listening(self):
        # Interrupt anything Jaguar is currently saying FIRST, before
        # the mic loop even has a chance to queue up another response.
        # This is what makes the Stop button actually stop speech
        # instead of just muting future turns.
        stop_speaking()

        with self._source_lock:
            self.running = False
            self._restart_microphone.set()
            self._interrupt_microphone()
        state.set_status("Idle")
        speak("Stopping listening.", language=state.get_language())
        print("Voice Listener Stopped")

    def _interrupt_microphone(self):
        with self._source_lock:
            source = self._source
            if source is None:
                return

            stream = getattr(source.stream, "pyaudio_stream", None)
            if stream is None:
                return

            try:
                if not stream.is_stopped():
                    stream.stop_stream()
            except (AttributeError, OSError, RuntimeError) as e:
                print("Could not interrupt microphone capture:", e)

    def _listen_for_confirmation(self, source, prompt):
        yes_tokens = {"yes", "yeah", "yep", "sure", "confirm", "ok", "okay"}
        no_tokens = {"no", "nope", "cancel", "don't", "dont", "stop"}
        for attempt in range(CONFIRMATION_LISTEN_ATTEMPTS):
            if self._restart_microphone.is_set() or not self.running:
                return None
            if not state.is_muted():
                message = (
                    prompt + " Say yes or no."
                    if attempt == 0
                    else "I didn't catch that. Please say yes or no."
                )
                speak(message, language=state.get_language())

            try:
                confirmation_audio = self.recognizer.listen(
                    source,
                    timeout=4,
                    phrase_time_limit=3,
                )
                confirmation_sr = languages.get_sr_code(state.get_language())
                confirmation_text = self.recognizer.recognize_google(
                    confirmation_audio,
                    language=confirmation_sr,
                ).casefold()
            except (sr.WaitTimeoutError, sr.UnknownValueError, sr.RequestError):
                continue
            except OSError:
                if self._restart_microphone.is_set() or not self.running:
                    return None
                raise
            except (RuntimeError, TypeError, ValueError):
                if self._restart_microphone.is_set() or not self.running:
                    return None
                continue

            normalized = " ".join(confirmation_text.split())
            tokens = set(re.findall(r"[a-z']+", normalized))
            if tokens & no_tokens:
                return "no"
            if tokens & yes_tokens or re.search(r"\bdo\s+it\b", normalized):
                return "yes"
        return None

    @staticmethod
    def _defer_unconfirmed_action(command, response, user_id=None, history_id=None):
        user_id = user_id or state.get_current_user_id()
        if user_id:
            state.add_web_pending_confirmation(user_id, command, response)
            message = (
                "I didn't hear a clear yes or no. I did not run the action. "
                "It is still pending in the Jaguar app for five minutes; "
                "approve it there or repeat your request."
            )
            status = "Awaiting confirmation..."
        else:
            message = (
                "I didn't hear a clear yes or no, so I did not run the action. "
                "Please repeat your request and answer yes or no."
            )
            status = "Listening..."
        state.add_history(command, response, user_id=history_id or user_id)
        state.set_text(message)
        state.set_status(status)
        if not state.is_muted():
            speak(message, language=state.get_language())

    def _resolve_or_defer_confirmation(
        self, command, response, decision, user_id=None, history_id=None
    ):
        if decision is None:
            if user_id is None and history_id is None:
                self._defer_unconfirmed_action(command, response)
                return None
            self._defer_unconfirmed_action(
                command,
                response,
                user_id=user_id,
                history_id=history_id,
            )
            return None
        token = (response.get("envelope") or {}).get("token")
        if user_id is None:
            return self.router.process_with_confirmation(token, decision)
        return self.router.process_with_confirmation(token, decision, user_id=user_id)

    # -------------------------
    # Shutdown Thread
    # -------------------------

    def shutdown(self):
        with self._source_lock:
            self.running = False
            self.stop_event.set()
            self._restart_microphone.set()
            self._interrupt_microphone()

    # -------------------------
    # Main Loop
    # -------------------------
    def run(self):
        while not self.stop_event.is_set():
            if not self.running:
                self.stop_event.wait(0.2)
                continue

            with self._source_lock:
                if not self.running:
                    continue
                self._restart_microphone.clear()
            try:
                with sr.Microphone() as source:
                    with self._source_lock:
                        self._source = source

                    self.recognizer.adjust_for_ambient_noise(source, duration=1)
                    print("Microphone Ready")

                    while self.running and not self.stop_event.is_set():
                        if self._restart_microphone.is_set():
                            break

                        try:
                            state.set_status("Listening...")

                            audio = self.recognizer.listen(
                                source, timeout=2, phrase_time_limit=8
                            )

                            sr_code = languages.get_sr_code(state.get_language())
                            recognized = self.recognizer.recognize_google(
                                audio,
                                language=sr_code,
                            )
                            command = (recognized or "").lower()

                            if self._restart_microphone.is_set() or not self.running:
                                break

                            print(f"User: {command}")

                            # Optional voice command to stop listening
                            if command in [
                                "stop listening",
                                "go idle",
                                "sleep",
                                "stop",
                            ]:
                                self.stop_listening()
                                continue

                            state.set_status("Processing...")

                            user_id = self.user_id
                            history_id = self.history_id
                            response = self.router.process(
                                command,
                                user_id=user_id,
                                history_id=history_id,
                            )

                            # A multi-step plan may need approval more than once.
                            if (
                                isinstance(response, dict)
                                and response.get("type") == "needs_confirmation"
                            ):
                                confirmation_deferred = False
                                while (
                                    isinstance(response, dict)
                                    and response.get("type") == "needs_confirmation"
                                ):
                                    if (
                                        self._restart_microphone.is_set()
                                        or not self.running
                                    ):
                                        break

                                    envelope = response.get("envelope") or {}
                                    prompt = envelope.get(
                                        "prompt", "Confirm this action?"
                                    )

                                    state.set_status("Awaiting confirmation...")
                                    decision = self._listen_for_confirmation(
                                        source, prompt
                                    )

                                    if (
                                        self._restart_microphone.is_set()
                                        or not self.running
                                    ):
                                        break

                                    try:
                                        resolved = self._resolve_or_defer_confirmation(
                                            command,
                                            response,
                                            decision,
                                            user_id=user_id,
                                            history_id=history_id,
                                        )
                                    except (
                                        KeyError,
                                        OSError,
                                        RuntimeError,
                                        TypeError,
                                        ValueError,
                                    ) as e:
                                        resolved = f"Sorry Sir, something went wrong running that action: {e}"

                                    if resolved is None:
                                        confirmation_deferred = True
                                        break
                                    response = resolved

                                if (
                                    self._restart_microphone.is_set()
                                    or not self.running
                                ):
                                    break

                                if confirmation_deferred:
                                    continue

                                if not state.is_muted():
                                    speak(response, language=state.get_language())

                                state.add_history(command, response, user_id=history_id)
                                state.set_text(response)
                                state.set_status("Listening...")
                                continue
                            # --- end confirmation branch ---

                            if not response:
                                response = "Done."

                            print(f"Jaguar: {response}")

                            state.set_text(response)
                            state.add_history(command, response, user_id=history_id)

                            if not state.is_muted():
                                speak(response, language=state.get_language())

                            state.set_status("Listening...")

                        except sr.WaitTimeoutError:
                            continue

                        except sr.UnknownValueError:
                            continue

                        except sr.RequestError:
                            print("Speech Recognition Offline")
                            state.set_status("Offline")
                            time.sleep(1)

                        except OSError:
                            if self._restart_microphone.is_set() or not self.running:
                                break
                            raise

                        except (
                            AttributeError,
                            KeyError,
                            RuntimeError,
                            TypeError,
                            ValueError,
                        ) as e:
                            if self._restart_microphone.is_set() or not self.running:
                                break
                            print("Listener Error:", e)
                            state.set_status("Listening...")

            except (OSError, RuntimeError, ValueError) as e:
                if self.stop_event.is_set():
                    break
                if self.running:
                    print("Microphone unavailable:", e)
                    state.set_status("No Microphone")
                    time.sleep(1)
            finally:
                with self._source_lock:
                    self._source = None
