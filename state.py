# ---------------------------------
# Jaguar AI - Shared State
# ---------------------------------
# Single source of truth for status/text/history, the current LLM
# configuration, the logged-in user, whether Jaguar is speaking right
# now, and any pending file/image attachment context. Flask (app.py),
# Streamlit (streamlit_app.py), the voice listener thread
# (listener.py), and the command router (router.py) all read and
# write through here.

import copy
import os
import threading
import time

from flask import logging

# overlay is imported lazily in set_status() to avoid requiring
# tkinter (and a display) at module import time in headless servers.



_lock = threading.RLock()

_current_status = "Idle"
_current_text = "Welcome to Jaguar AI"
_history = {}
_web_pending_confirmations = {}
_muted = False

# ---------------------------------
# Speaking state (for the Stop button)
# ---------------------------------
_is_speaking = False


def set_speaking(speaking: bool):
    global _is_speaking
    with _lock:
        _is_speaking = bool(speaking)


def is_speaking() -> bool:
    with _lock:
        return _is_speaking


# ---------------------------------
# Logged-in user (set by auth.py on login/logout)
# ---------------------------------
# The voice listener thread has no Flask request context, so it can't
# see flask_login's current_user. Login/logout mirrors the id here so
# voice-originated exchanges can still be saved to Firebase under the
# right account.

_current_user_id = None
_current_username = None


def set_current_user(user_id, username):
    global _current_user_id, _current_username
    with _lock:
        _current_user_id = user_id
        _current_username = username


def get_current_user_id():
    with _lock:
        return _current_user_id


def get_current_username():
    with _lock:
        return _current_username


# ---------------------------------
# Pending attachment (uploaded file/image context)
# ---------------------------------
# When a user uploads a document or image via /upload, we stash its
# extracted text/summary here. The router prepends it to the *next*
# message so "read this and summarize it" style requests work whether
# the follow-up came from typing or from voice.

_pending_attachment = None


def set_pending_attachment(context_text: str):
    global _pending_attachment
    with _lock:
        _pending_attachment = context_text

def has_pending_attachment() -> bool:
    with _lock:
        return bool(_pending_attachment)


def get_and_clear_pending_attachment():
    global _pending_attachment
    with _lock:
        value = _pending_attachment
        _pending_attachment = None
        return value


# ---------------------------------
# LLM configuration
# ---------------------------------
# Used by router.py whenever a typed/spoken command doesn't match one
# of the built-in commands - instead of "Sorry Sir, I didn't
# understand", the text is handed to the LLM.

DEFAULT_SYSTEM_PROMPT = (
    "You are Jaguar, a powerful local AI agent integrated directly into the user's Windows PC. "
    "Use dedicated Python tools for local actions: get_current_directory for pwd, "
    "list_directory for directory listings, read_file/write_file for workspace files, "
    "and open_application for launching apps. "
    "Use run_shell_command only when no dedicated tool can perform the requested action; "
    "never generate shell commands for file listing or application launch. "
    "NEVER tell the user that you are a 'cloud AI' or that you 'cannot access their computer.' "
    "If the user asks you to do something on their PC, use your tools to do it. "
    "Keep responses concise, natural, and helpful."
)

_llm_config = {
    "enabled": True,
    "provider": "Gemini",          # "GEMINI", "Claude (Anthropic)", "Gemini", or "Ollama (local)"
    "api_key": "",
    "model": "gemini-3.5-flash-lite",
    "temperature": 0.7,
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
    "ollama_host": "",
    # --- Optional local tool-use ---
    "tools_enabled": True,
    "workspace_dir": os.path.expanduser("~"),
}
_default_llm_config = dict(_llm_config)
_user_llm_configs = {}

# Pending confirmation envelopes keyed by uuid token. Both UI surfaces
# (Streamlit button, voice listener) need to find a pending action to
# either approve or deny; the executor stores one here until the user
# responds, then pops it.
_pending_confirmations = {}
_approved_document_directories = set()

DEFAULT_LANGUAGE = "English"
_language = DEFAULT_LANGUAGE


def set_language(language):
    global _language
    with _lock:
        _language = language


def get_language():
    with _lock:
        return _language


def set_status(status):
    global _current_status
    with _lock:
        _current_status = status
    # GUI updates go through the overlay's thread-safe queue.
    # Import overlay lazily so headless servers don't require tkinter.
    try:
        import overlay
        overlay.update_overlay(status)
    except (ImportError, OSError, RuntimeError, AttributeError):
        logging.getLogger(__name__).exception(
            "Failed to update Jaguar overlay"
        )

def set_text(text):
    global _current_text
    with _lock:
        _current_text = text


def _history_key(user_id=None):
    return str(user_id or get_current_user_id() or "")


def add_history(user_text, assistant_text, user_id=None):
    key = _history_key(user_id)
    with _lock:
        _history.setdefault(key, []).append({
            "user": user_text,
            "assistant": assistant_text
        })


def update_pending_confirmation_history(token, assistant_text, user_id=None):
    key = _history_key(user_id)
    with _lock:
        for entry in reversed(_history.get(key, [])):
            assistant = entry.get("assistant")
            envelope = assistant.get("envelope", {}) if isinstance(assistant, dict) else {}
            if (
                isinstance(assistant, dict)
                and assistant.get("type") == "needs_confirmation"
                and envelope.get("token") == token
            ):
                entry["assistant"] = assistant_text
                return True
        return False


def clear_history(user_id=None):
    key = _history_key(user_id)
    with _lock:
        _history.pop(key, None)


def get_status():
    with _lock:
        return _current_status, _current_text


def get_history(user_id=None):
    key = _history_key(user_id)
    with _lock:
        return list(_history.get(key, []))


def add_web_pending_confirmation(user_id, user_text, response):
    envelope = (response.get("envelope") or {}) if isinstance(response, dict) else {}
    token = envelope.get("token")
    if not token:
        return
    with _lock:
        _web_pending_confirmations[token] = {
            "user_id": str(user_id or ""),
            "user": str(user_text or ""),
            "assistant": response,
            "expires_at": time.time() + 300,
        }


def remove_web_pending_confirmation(token, user_id=None):
    with _lock:
        pending = _web_pending_confirmations.get(token)
        if pending is None:
            return
        if user_id is not None and pending["user_id"] != str(user_id or ""):
            return
        _web_pending_confirmations.pop(token, None)


def get_web_pending_confirmations(user_id):
    user_id = str(user_id or "")
    with _lock:
        now = time.time()
        expired = [
            token
            for token, pending in _web_pending_confirmations.items()
            if pending["expires_at"] <= now
        ]
        for token in expired:
            _web_pending_confirmations.pop(token, None)
        return [
            {"user": pending["user"], "assistant": pending["assistant"]}
            for pending in _web_pending_confirmations.values()
            if pending["user_id"] == user_id
        ]


def clear_web_pending_confirmations(user_id):
    user_id = str(user_id or "")
    with _lock:
        tokens = [
            token
            for token, pending in _web_pending_confirmations.items()
            if pending["user_id"] == user_id
        ]
        for token in tokens:
            _web_pending_confirmations.pop(token, None)


def set_muted(muted):
    global _muted
    with _lock:
        _muted = bool(muted)


def is_muted():
    with _lock:
        return _muted


def set_llm_config(user_id=None, **kwargs):
    """Update one or more LLM settings (provider, api_key, model,
    temperature, system_prompt, ollama_host, enabled, tools_enabled,
    workspace_dir). When user_id is supplied, keep settings isolated
    from the process-wide defaults and other users."""
    with _lock:
        if user_id is None:
            _llm_config.update(kwargs)
        else:
            config = _user_llm_configs.setdefault(
                str(user_id),
                dict(_default_llm_config),
            )
            config.update(kwargs)


def get_llm_config(user_id=None):
    with _lock:
        config = (
            _llm_config
            if user_id is None
            else _user_llm_configs.get(str(user_id), _default_llm_config)
        )
        return copy.deepcopy(config)


# ---------------------------------
_current_listener = None


def set_listener(listener):
    global _current_listener
    with _lock:
        _current_listener = listener


def get_listener():
    with _lock:
        return _current_listener# ---------------------------------

def push_pending_confirmation(token, envelope):
    with _lock:
        now = time.time()
        expired = [
            pending_token
            for pending_token, pending in _pending_confirmations.items()
            if pending.get("expires_at", float("inf")) <= now
        ]
        for pending_token in expired:
            _pending_confirmations.pop(pending_token, None)
        _pending_confirmations[token] = envelope


def pop_pending_confirmation(token, user_id=None):
    pending, _expired = take_pending_confirmation(token, user_id=user_id)
    return pending


def take_pending_confirmation(token, user_id=None):
    with _lock:
        envelope = _pending_confirmations.get(token)
        if envelope is None:
            return None, False

        stored_user_id = envelope.get("user_id")

        # A confirmation created for a specific user can only be taken
        # by that user. Reject missing user_id for user-scoped tokens.
        if stored_user_id is not None:
            if user_id is None:
                return None, False
            if str(stored_user_id) != str(user_id):
                return None, False

        envelope = _pending_confirmations.pop(token, None)
        if envelope is None:
            return None, False
        expired = envelope.get("expires_at", 0) <= time.time()
        return (None, True) if expired else (envelope, False)


def remember_document_directory_approval(user_id, workspace_dir, directory):
    key = (
        str(user_id or ""),
        os.path.normcase(os.path.realpath(os.path.abspath(workspace_dir))),
        os.path.normcase(os.path.realpath(os.path.abspath(directory))),
    )
    with _lock:
        _approved_document_directories.add(key)


def has_document_directory_approval(user_id, workspace_dir, directory):
    key = (
        str(user_id or ""),
        os.path.normcase(os.path.realpath(os.path.abspath(workspace_dir))),
        os.path.normcase(os.path.realpath(os.path.abspath(directory))),
    )
    with _lock:
        return key in _approved_document_directories


def peek_pending_confirmation(token):
    with _lock:
        envelope = _pending_confirmations.get(token)
        if envelope is None:
            return None
        if envelope.get("expires_at", 0) <= time.time():
            _pending_confirmations.pop(token, None)
            return None
        return dict(envelope)
