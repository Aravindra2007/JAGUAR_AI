"""Server-side risk classification and one-use grants for autonomous actions."""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
from enum import Enum
from typing import Any, Dict


class RiskLevel(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


_GRANT_TTL_SECONDS = 60
_grant_lock = threading.Lock()
_action_grants: Dict[str, Dict[str, Any]] = {}


def _is_sensitive_config_path(path: str) -> bool:
    normalized = str(path or "").replace("\\", "/").casefold()
    name = normalized.rsplit("/", 1)[-1]
    parts = {part for part in normalized.split("/") if part}
    sensitive_directories = {
        ".aws",
        ".azure",
        ".docker",
        ".gnupg",
        ".kube",
        ".ssh",
    }
    sensitive_files = {
        ".bashrc",
        ".envrc",
        ".git-credentials",
        ".gitconfig",
        ".netrc",
        ".npmrc",
        ".pypirc",
        ".profile",
        ".zshrc",
        "application_default_credentials.json",
        "authorized_keys",
        "credentials",
        "dockerconfig.json",
        "id_ed25519",
        "id_rsa",
        "powershell_profile.ps1",
        "secrets.json",
        "terraform.tfstate",
    }
    return (
        bool(parts & sensitive_directories)
        or ".git/hooks" in normalized
        or name in sensitive_files
        or name.startswith(("credentials.", "secrets."))
        or name in {
            ".env",
            ".env.example",
            "requirements.txt",
            "pyproject.toml",
            "setup.cfg",
            "tox.ini",
            "dockerfile",
            "docker-compose.yml",
        }
        or name.startswith(".env.")
        or name.startswith(("config.", "settings."))
        or name.endswith((
            ".ini",
            ".toml",
            ".yaml",
            ".yml",
            ".conf",
            ".bicep",
            ".tf",
            ".pem",
            ".key",
            ".p12",
            ".pfx",
        ))
        or f"/{normalized}".endswith((
            "/.vscode/tasks.json",
            "/.vscode/launch.json",
        ))
        or "/.github/workflows/" in f"/{normalized}"
    )


def classify_action(surface: str, action: str, inputs: Dict[str, Any]) -> RiskLevel:
    """Classify from trusted server-side action semantics, never model labels."""
    action = str(action or "").casefold()
    if surface == "tool":
        if action in {
            "open_application",
            "open_website",
            "list_directory",
            "get_current_directory",
            "read_file",
            "create_folder",
            "open_folder",
            "set_reminder",
        }:
            return RiskLevel.LOW
        if action == "write_file":
            return (
                RiskLevel.MEDIUM
                if _is_sensitive_config_path(inputs.get("path", ""))
                else RiskLevel.LOW
            )
        if action == "run_shell_command":
            return RiskLevel.MEDIUM
        if action == "close_app":
            return RiskLevel.MEDIUM
        if action.startswith("desktop_"):
            return RiskLevel.HIGH
        return RiskLevel.HIGH

    if surface == "plan":
        if action in {
            "open_website",
            "search",
            "search_jobs",
            "filter_jobs",
            "generate_answers",
            "wait",
            "screenshot",
            "speak",
            "store_results",
            "done",
        }:
            return RiskLevel.LOW
        if action in {"apply_jobs", "apply_job", "fill_form", "click", "press", "type"}:
            return RiskLevel.HIGH
        return RiskLevel.HIGH

    return RiskLevel.HIGH


def requires_confirmation(surface: str, action: str, inputs: Dict[str, Any]) -> bool:
    risk = classify_action(surface, action, inputs)
    if risk is RiskLevel.LOW:
        return False
    if risk is RiskLevel.MEDIUM:
        trusted = {
            item.strip().casefold()
            for item in os.getenv("JAGUAR_TRUSTED_ACTIONS", "").split(",")
            if item.strip()
        }
        return f"{surface}:{action.casefold()}" not in trusted
    return True


def action_fingerprint(action: str, payload: Dict[str, Any]) -> str:
    encoded = json.dumps(
        {"action": action, "payload": payload},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def issue_action_grant(
    user_id: str,
    surface: str,
    action: str,
    fingerprint: str,
) -> str:
    """Create a short-lived, one-use grant after a verified user approval."""
    token = secrets.token_urlsafe(32)
    with _grant_lock:
        _purge_expired_grants()
        _action_grants[token] = {
            "user_id": str(user_id),
            "surface": surface,
            "action": action.casefold(),
            "fingerprint": fingerprint,
            "expires_at": time.time() + _GRANT_TTL_SECONDS,
        }
    return token


def consume_action_grant(
    token: str,
    user_id: str,
    surface: str,
    action: str,
    fingerprint: str,
) -> bool:
    if not token:
        return False
    with _grant_lock:
        grant = _action_grants.get(token)
        if grant is None:
            return False
        if grant["expires_at"] <= time.time():
            _action_grants.pop(token, None)
            return False
        if (
            grant["user_id"] != str(user_id)
            or grant["surface"] != surface
            or grant["action"] != action.casefold()
            or grant["fingerprint"] != fingerprint
        ):
            return False
        _action_grants.pop(token, None)
        return True


def _purge_expired_grants() -> None:
    now = time.time()
    expired = [
        token
        for token, grant in _action_grants.items()
        if grant["expires_at"] <= now
    ]
    for token in expired:
        _action_grants.pop(token, None)
